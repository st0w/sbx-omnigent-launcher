"""
Where a run's pipeline was read, kept so a resume reads it there again.

With ``--pipeline-in-repo`` a new run reads its pipeline, and builds on
the code, at the commit the repository's default branch is at when it
starts. A resume must read the same pipeline: the default branch has
moved since, and a pipeline read from its new commit could change what
the stages already finished meant, or name stages the run never had.

So a new run records, in its own folder, the repository, the
pipeline's path, the branch and the commit, before any session starts
(:meth:`PipelineSource.start`). The record is read back by
:mod:`sbx_omnigent.runner.repo_resume`. It proves nothing alone:
whoever can write the run's folder could write one, so the resume
reads the pipeline at its commit only when that commit is on the
default branch, which holds only what was reviewed and merged.
"""

from __future__ import annotations

from collections.abc import Callable

from pydantic import BaseModel, ConfigDict, Field, StrictStr

from sbx_omnigent.runner.errors import PipelineRunError
from sbx_omnigent.worktrees import WorktreeManager, _run_default

#: Runs a git command and returns its output.
Git = Callable[[list[str]], str]

#: The record's name in the run's folder.
RECORD = 'pipeline-source.json'


class PipelineSource(BaseModel):
    """
    The repository, path and commit a run's pipeline was read at.

    :param repo: The repository on GitHub, as ``--publish-repo``.
    :param path: The pipeline's path inside it.
    :param branch: Its default branch.
    :param commit: That branch's commit when the pipeline was read,
        which the run builds on.
    """

    model_config = ConfigDict(frozen=True, extra='forbid')

    repo: StrictStr = Field(pattern=r'^https://github\.com/')
    path: StrictStr = Field(min_length=1)
    branch: StrictStr = Field(pattern=r'^[^\s~^:?*\[\\]+$')
    commit: StrictStr = Field(pattern=r'^[0-9a-f]{40}$')

    def start(
        self,
        hub: str,
        worktrees: WorktreeManager,
        run_id: str,
        *,
        git: Git = _run_default,
    ) -> None:
        """
        Pin a new run's clone to :attr:`commit`, and record where.

        Every stage is cut from :attr:`branch` of the run's own clone,
        which was fetched later than the pipeline was read, so the
        branch is pointed back at the commit. The record is what a
        resume reads the pipeline at.

        :param hub: The run's clone.
        :param worktrees: Keeps the run's folder, the record's home.
        :param run_id: The run.
        :param git: Runs a git command (injected in tests).
        :raises click.ClickException: If git fails.
        :raises PipelineRunError: If the record cannot be written, so
            the run could not be resumed.
        """
        git([
            'git', '-C', hub, 'update-ref',
            f'refs/heads/{self.branch}', self.commit,
        ])
        text = self.model_dump_json(indent=2) + '\n'
        if not worktrees.write_run_artifact(run_id, RECORD, text):
            raise PipelineRunError(
                f'could not record in its folder which commit the run '
                f'read its pipeline at ({self.commit}), so it could not '
                f'be resumed'
            )
