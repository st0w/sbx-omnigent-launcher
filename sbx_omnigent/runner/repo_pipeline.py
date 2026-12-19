"""
A pipeline read from its repository on GitHub, at one commit.

A run an agent starts must do only what was reviewed and merged. So
with ``--pipeline-in-repo`` the runner takes both the pipeline and the
code it builds on from the repository's default branch on GitHub, as
it stands when the run starts, never from a checkout an agent can
change, and never from a local copy someone has to keep current:

- the run's mirror of the repository is fetched with the publish token
  (see :mod:`sbx_omnigent.mirrors`), and the default branch's commit
  is read from it;
- only the pipeline's own folder, at that commit, is written into a
  private temporary folder (regular files only: a link or a
  submodule is refused), and the pipeline is loaded from there held
  to that folder (see :mod:`sbx_omnigent.pipeline.confine`), plus the
  folder of the bases the launcher ships, which it may extend;
- the run builds on that very commit, even if the branch moves before
  the run's own clone is made (:class:`PinnedBase`).

The temporary folder is removed once the agents are installed, the
last step that reads it, and in any case when the process ends.
"""

from __future__ import annotations

import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

import click

from sbx_omnigent.mirrors import on_github, repo_identity
from sbx_omnigent.pipeline.errors import PipelineError
from sbx_omnigent.pipeline.load import load_pipeline
from sbx_omnigent.pipeline.model import PipelineConfig
from sbx_omnigent.worktrees import _run_default

#: Runs a git command and returns its output.
Git = Callable[[list[str]], str]

#: The bases the launcher ships, which a pipeline may extend.
LAUNCHER_BASES = Path(__file__).resolve().parents[2] / 'pipelines'


def in_repo_path(value: str) -> str:
    """
    Refuse a pipeline path that is not a file inside the repository.

    :param value: ``--pipeline-in-repo``.
    :returns: *value*, a relative path to a YAML file.
    :raises click.BadParameter: For an absolute path, a ``..``, an
        empty part, or a file that is not YAML.
    """
    path = PurePosixPath(value)
    if (
        not value
        or path.is_absolute()
        or '\\' in value
        or any(part in ('', '.', '..') for part in value.split('/'))
        or path.suffix not in ('.yaml', '.yml')
    ):
        raise click.BadParameter(
            f'{value!r} is not the path of a .yaml file inside the '
            f'repository, such as omnigent/pipeline.yaml'
        )
    return value


@dataclass(frozen=True)
class PinnedBase:
    """
    The commit a run builds on, whatever its branch does meanwhile.

    :param branch: The repository's default branch.
    :param commit: Its commit when the pipeline was read.
    """

    branch: str
    commit: str

    def pin(self, hub: str, *, git: Git = _run_default) -> None:
        """
        Point the run's clone's *branch* at :attr:`commit`.

        Every stage is cut from that branch of the run's own clone,
        which was fetched later than the pipeline was read.

        :param hub: The run's clone.
        :param git: Runs a git command (injected in tests).
        :raises click.ClickException: If git fails.
        """
        git([
            'git', '-C', hub, 'update-ref',
            f'refs/heads/{self.branch}', self.commit,
        ])


@dataclass
class RepoPipeline:
    """
    A pipeline read from the repository, and where it was read.

    :param config: The pipeline.
    :param base: The branch and commit it was read at.
    :param folder: The temporary folder it was written to.
    """

    config: PipelineConfig
    base: PinnedBase
    folder: tempfile.TemporaryDirectory[str]

    def release(self) -> None:
        """Remove the temporary folder, once nothing reads it."""
        self.folder.cleanup()


def read_pipeline(
    mirror: str, repo_url: str, path: str, *, git: Git = _run_default
) -> RepoPipeline:
    """
    Read the pipeline at *path* from the default branch of *mirror*.

    :param mirror: The run's mirror of *repo_url*, just fetched.
    :param repo_url: The repository on GitHub.
    :param path: The pipeline's path inside it.
    :param git: Runs a git command (injected in tests).
    :returns: The pipeline, and the commit it was read at.
    :raises click.ClickException: When *repo_url* is not on GitHub,
        the branch or the pipeline cannot be read, or the pipeline is
        refused: malformed, naming a file outside its folder, or for
        another repository or branch.
    """
    if not on_github(repo_url):
        raise click.ClickException(
            f'--pipeline-in-repo reads the pipeline from GitHub, but the '
            f'repository is {repo_url!r}: pass its https://github.com/ '
            f'URL as --publish-repo'
        )
    branch = git(['git', '-C', mirror, 'symbolic-ref', '--short', 'HEAD'])
    branch = branch.strip()
    commit = git([
        'git', '-C', mirror, 'rev-parse', '--verify',
        f'refs/heads/{branch}^{{commit}}',
    ]).strip()
    folder = tempfile.TemporaryDirectory(prefix='sbx-pipeline-')
    try:
        root = Path(folder.name) / 'tree'
        own = PurePosixPath(path).parent
        _extract(mirror, commit, own, root, git)
        try:
            config = load_pipeline(
                root / path, within=(root / own, LAUNCHER_BASES)
            )
        except PipelineError as exc:
            raise click.ClickException(
                f'the pipeline {path} on {branch} at {commit[:12]} is '
                f'refused: {exc}'
            ) from exc
        _refuse_another(config, repo_url, branch)
    except BaseException:
        folder.cleanup()
        raise
    click.echo(f'[pipeline] {path} from {repo_url}, {branch} at {commit}')
    return RepoPipeline(config, PinnedBase(branch, commit), folder)


def _extract(
    mirror: str, commit: str, own: PurePosixPath, root: Path, git: Git
) -> None:
    """
    Write the files of the pipeline's folder at *commit* under *root*.

    Each file is written here, from git's own listing, rather than
    unpacked from an archive: only regular files are taken, at paths
    checked first. A link or a submodule is refused, since either can
    lead outside the folder that was reviewed.

    :param mirror: The mirror.
    :param commit: The commit.
    :param own: The pipeline's folder in the repository.
    :param root: Where its files go, at their paths in the repository.
    :param git: Runs a git command.
    :raises click.ClickException: If git fails, the folder is not in
        the commit, or it holds a link, a submodule or a path that
        could lead out of *root*.
    """
    prefix = '' if str(own) == '.' else f'{own}/'
    listing = git([
        'git', '-C', mirror, 'ls-tree', '-r', '-z', '--full-tree', commit,
    ])
    found = False
    for entry in filter(None, listing.split('\0')):
        meta, name = entry.split('\t', 1)
        if not name.startswith(prefix):
            continue
        found = True
        mode, _kind, oid = meta.split()
        if mode not in _FILE_MODES or not _safe(name):
            raise click.ClickException(
                f'{name} at {commit[:12]} is not a plain file: the '
                f"pipeline's folder may hold only files"
            )
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(_blob(mirror, oid))
    if not found:
        raise click.ClickException(
            f'there is no folder {own} at {commit[:12]}'
        )


#: The tree modes of a regular file, and of an executable one.
_FILE_MODES = ('100644', '100755')


def _safe(name: str) -> bool:
    """:returns: Whether *name* is a relative path with no ``..``."""
    return not name.startswith('/') and all(
        part not in ('', '.', '..') for part in name.split('/')
    )


def _blob(mirror: str, oid: str) -> bytes:
    """
    A file's bytes, as git holds them.

    :param mirror: The mirror.
    :param oid: The file's object id.
    :returns: Its bytes.
    :raises click.ClickException: If git cannot read it.
    """
    proc = subprocess.run(
        ['git', '-C', mirror, 'cat-file', 'blob', oid],
        capture_output=True, check=False,
    )
    if proc.returncode != 0:
        raise click.ClickException(
            f'cannot read {oid} from {mirror}: '
            f'{proc.stderr.decode(errors="replace").strip()}'
        )
    return proc.stdout


def _refuse_another(
    config: PipelineConfig, repo_url: str, branch: str
) -> None:
    """
    Refuse a pipeline for another repository or another branch.

    :param config: The pipeline read.
    :param repo_url: The repository it was read from.
    :param branch: The branch it was read from.
    :raises click.ClickException: When its ``repo:`` or
        ``base_branch:`` names another.
    """
    if repo_identity(config.repo) != repo_identity(repo_url):
        raise click.ClickException(
            f'the pipeline read from {repo_url} sets repo: {config.repo}; '
            f'set it to {repo_url}, so the run builds on the code it was '
            f'read with'
        )
    if config.base_branch not in (None, branch):
        raise click.ClickException(
            f'the pipeline read from {branch} sets base_branch: '
            f'{config.base_branch}; a pipeline read from the repository '
            f'builds on the branch it was read from'
        )
