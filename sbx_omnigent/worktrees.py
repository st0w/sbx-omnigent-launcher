"""
Host-side git for swarms and pipeline runs: the trusted plane.

Nothing here runs inside a microVM. A per-swarm coordinator drives the
CLI below (via ``sys_os_shell``) to feed the sandbox mount path built
in :mod:`sbx_omnigent.launcher`; the pipeline runner drives
:class:`WorktreeManager` directly.

:class:`WorktreeManager` only composes the parts and offers their
methods under one name, which every caller holds:

- :class:`~sbx_omnigent.swarm_worktrees.SwarmWorktrees`: the canonical
  mirror and a swarm's worktree (see
  ``docs/COLLABORATIVE_SWARM_DESIGN.md``);
- :mod:`sbx_omnigent.run_git`: a pipeline run's hub and node clones;
- :class:`~sbx_omnigent.publish_auth.PublishIdentity`: every push and
  ``gh`` call, as the publish identity;
- :class:`~sbx_omnigent.github_calls.GitHubCalls`: issues, labels and
  pull request edits on the publish repository.

``worktree_root`` MUST match the server's ``sandbox.sbx.worktree_root``
so the launcher can bind-mount the worktrees this module creates.
"""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

import click

from sbx_omnigent.clone_excludes import write_ignored
from sbx_omnigent.github_calls import GitHubCalls
from sbx_omnigent.publish_auth import PublishIdentity
from sbx_omnigent.record_paths import RecordPaths
from sbx_omnigent.run_git.clone_state import CloneState
from sbx_omnigent.run_git.disposal import RunDisposal
from sbx_omnigent.run_git.files import RunFiles
from sbx_omnigent.run_git.hub import RunHub
from sbx_omnigent.run_git.node_clones import NodeClones
from sbx_omnigent.run_git.publish import NodePublisher
from sbx_omnigent.run_git.reader_trees import ReaderTrees
from sbx_omnigent.run_git.tracked_files import TrackedFiles
from sbx_omnigent.safe_names import validate_name
from sbx_omnigent.swarm_worktrees import SwarmWorktrees

if TYPE_CHECKING:
    from collections.abc import Callable


def _run_default(
    cmd: list[str],
    *,
    cwd: str | None = None,
    env: dict[str, str] | None = None,
) -> str:
    """
    Run a command, returning stdout and failing loud on error.

    :param cmd: Full argv, e.g. ``["git", "clone", url, dest]``.
    :param cwd: Working directory, or ``None`` for the current one.
    :param env: Full environment for the child, or ``None`` to inherit
        this process's. Used to scope a publish token to just the
        commands that need it (see
        :meth:`~sbx_omnigent.publish_auth.PublishIdentity.run_publish`).
    :returns: Captured stdout.
    :raises click.ClickException: If the command exits non-zero.
    """
    proc = subprocess.run(
        cmd, cwd=cwd, env=env, capture_output=True, text=True
    )
    if proc.returncode != 0:
        raise click.ClickException(
            f'command failed (rc={proc.returncode}): '
            f'{" ".join(cmd)}\n{proc.stderr.strip()}'
        )
    return proc.stdout


class WorktreeManager:
    """
    Canonical mirrors, swarm worktrees and pipeline run clones.

    Builds each part once and offers its methods as its own, so a
    caller holds one object. See the module docstring for the parts.

    :param canonical_root: Host dir holding ``<name>.git`` bare mirrors.
    :param worktree_root: Host dir holding per-swarm worktrees; MUST
        equal the server's ``sandbox.sbx.worktree_root`` so the launcher
        can bind-mount them.
    :param default_branch: Base branch cut from and merged into
        (e.g. ``"main"``).
    :param run: Command runner (injectable for tests); defaults to
        :func:`_run_default`.
    :param publish_token: Token for the identity that pushes and opens
        PRs, OR a zero-arg callable returning one; ``None`` = the
        host's own git/gh credentials. See
        :class:`~sbx_omnigent.publish_auth.PublishIdentity`, and prefer
        the callable.
    :param pipeline: The pipeline whose run records (retained bundles,
        disk measurements) this manager files; see
        :class:`~sbx_omnigent.record_paths.RecordPaths`.
    :param share_tree: Gives this process what agent VMs wrote in a
        tree, before its git reads or changes it; ``None`` when this
        process is the user sbx writes as (see
        :meth:`~sbx_omnigent.run_git.clone_state.CloneState.take_back`).
    """

    def __init__(
        self,
        *,
        canonical_root: str,
        worktree_root: str,
        default_branch: str = 'main',
        run: Callable[..., str] = _run_default,
        publish_token: str | Callable[[], str | None] | None = None,
        pipeline: str | None = None,
        share_tree: Callable[[str], None] | None = None,
    ) -> None:
        records = RecordPaths(canonical_root, None if (
            pipeline is None
        ) else validate_name(pipeline, 'pipeline name'))
        self.publisher = PublishIdentity(
            run=run, publish_token=publish_token
        )
        run_publish = self.publisher.run_publish
        self.github = GitHubCalls(run_publish=run_publish)
        self.swarms = SwarmWorktrees(
            canonical_root=canonical_root,
            worktree_root=worktree_root,
            default_branch=default_branch,
            run=run,
            run_publish=run_publish,
        )
        self.run_files = RunFiles(
            worktree_root=worktree_root, records=records
        )
        self.hub = RunHub(
            run=run,
            files=self.run_files,
            ensure_canonical=self.swarms.ensure_canonical,
        )
        self.clone_state = CloneState(
            run=run, share_tree=share_tree, files=self.run_files,
            hub=self.hub,
        )
        take_back = self.clone_state.take_back
        self.disposal = RunDisposal(
            worktree_root=worktree_root, files=self.run_files,
            take_back=take_back,
        )
        self.tracked_files = TrackedFiles(take_back=take_back)
        self.node_clones = NodeClones(
            run=run,
            default_branch=default_branch,
            files=self.run_files,
            hub=self.hub,
            take_back=take_back,
            remove_under_root=self.disposal.remove_under_root,
        )
        self.reader_trees = ReaderTrees(
            run=run, files=self.run_files, hub=self.hub,
            remove_under_root=self.disposal.remove_under_root,
        )
        self.node_publisher = NodePublisher(
            run=run,
            run_publish=run_publish,
            default_branch=default_branch,
            files=self.run_files,
            hub=self.hub,
            take_back=take_back,
        )
        self._offer_swarm_calls()
        self._offer_run_calls()

    def _offer_swarm_calls(self) -> None:
        """Offer the publish and swarm methods as this object's own."""
        self.publish_token = self.publisher.publish_token
        self.run_publish = self.publisher.run_publish
        self.create_issue = self.github.create_issue
        self.ensure_labels = self.github.ensure_labels
        self.list_issues = self.github.list_issues
        self.edit_pr_body = self.github.edit_pr_body
        self.base_contains = self.github.base_contains
        self.branch_for = self.swarms.branch_for
        self.canonical_path = self.swarms.canonical_path
        self.worktree_path = self.swarms.worktree_path
        self.ensure_canonical = self.swarms.ensure_canonical
        self.create_swarm_worktree = self.swarms.create_swarm_worktree
        self.commit_worktree = self.swarms.commit_worktree
        self.publish_swarm = self.swarms.publish_swarm
        self.dispose_swarm = self.swarms.dispose_swarm

    def _offer_run_calls(self) -> None:
        """Offer the pipeline run methods as this object's own."""
        files, hub, state = self.run_files, self.hub, self.clone_state
        self.run_dir = files.run_dir
        self.run_state_path = files.run_state_path
        self.write_run_state = files.write_run_state
        self.read_run_state = files.read_run_state
        self.write_run_artifact = files.write_run_artifact
        self.read_run_artifact = files.read_run_artifact
        self.node_worktree_path = files.node_worktree_path
        self.metrics_path = files.metrics_path
        self.retained_bundle_path = files.retained_bundle_path
        self.create_run = hub.create_run
        self.node_branch = hub.node_branch
        self.hub_branch_tip = hub.hub_branch_tip
        self.hub_ref_tip = hub.hub_ref_tip
        self.branch_contains = hub.branch_contains
        self.node_branch_exists = hub.node_branch_exists
        self.node_diff_files = hub.node_diff_files
        self.node_added_lines = hub.node_added_lines
        self.alias_node_branch = hub.alias_node_branch
        self.retain_node_bundle = hub.retain_node_bundle
        self.node_ahead_of_hub = state.node_ahead_of_hub
        self.node_matches_hub = state.node_matches_hub
        self.node_is_dirty = state.node_is_dirty
        self.wait_for_node_settle = state.wait_for_node_settle
        self.write_ignored_file = write_ignored
        self.write_tracked_file = self.tracked_files.write_tracked_file
        self.read_tracked_file = self.tracked_files.read_tracked_file
        self.create_node_worktree = self.node_clones.create_node_worktree
        self.reseed_node_worktree = self.node_clones.reseed_node_worktree
        self.commit_node = self.node_clones.commit_node
        self.merge_node_into = self.node_clones.merge_node_into
        self.create_review_snapshot = (
            self.reader_trees.create_review_snapshot
        )
        self.create_judge_worktree = self.reader_trees.create_judge_worktree
        self.dispose_node_worktrees = self.disposal.dispose_node_worktrees
        self.dispose_run = self.disposal.dispose_run
        self.publish_node = self.node_publisher.publish_node


# ── CLI (the coordinator invokes this via sys_os_shell) ───────────


@click.group()
@click.option(
    '--canonical-root',
    envvar='OMNI_SBX_CANONICAL_ROOT',
    required=True,
    help='Host dir holding <name>.git bare mirrors.',
)
@click.option(
    '--worktree-root',
    envvar='OMNI_SBX_WORKTREE_ROOT',
    required=True,
    help='Host dir for per-swarm worktrees (match sbx.worktree_root).',
)
@click.option(
    '--default-branch',
    envvar='OMNI_SBX_DEFAULT_BRANCH',
    default='main',
    show_default=True,
    help='Base branch cut from and merged into.',
)
@click.pass_context
def cli(
    ctx: click.Context,
    canonical_root: str,
    worktree_root: str,
    default_branch: str,
) -> None:
    """Manage per-swarm git worktrees (trusted plane)."""
    ctx.obj = WorktreeManager(
        canonical_root=canonical_root,
        worktree_root=worktree_root,
        default_branch=default_branch,
    )


@cli.command('ensure-canonical')
@click.option('--repo-url', required=True)
@click.pass_obj
def _ensure_canonical(mgr: WorktreeManager, repo_url: str) -> None:
    """Create-or-refresh the canonical bare mirror; print its path."""
    click.echo(mgr.ensure_canonical(repo_url))


@cli.command('create-swarm')
@click.option('--swarm-id', required=True)
@click.option('--repo-url', required=True)
@click.option('--base-branch', default=None)
@click.pass_obj
def _create_swarm(
    mgr: WorktreeManager,
    swarm_id: str,
    repo_url: str,
    base_branch: str | None,
) -> None:
    """Cut a worktree on task/<swarm-id>; print its path."""
    click.echo(mgr.create_swarm_worktree(swarm_id, repo_url, base_branch))


@cli.command('commit-swarm')
@click.option('--swarm-id', required=True)
@click.option('--message', required=True)
@click.option(
    '--author', default=None, help="Commit author 'Name <email>' (the coder)."
)
@click.pass_obj
def _commit_swarm(
    mgr: WorktreeManager,
    swarm_id: str,
    message: str,
    author: str | None,
) -> None:
    """Commit the worktree's approved state on the host."""
    made = mgr.commit_worktree(swarm_id, message=message, author=author)
    click.echo('committed' if made else 'nothing-to-commit')


@cli.command('publish-swarm')
@click.option('--swarm-id', required=True)
@click.option('--repo-url', required=True)
@click.option('--title', required=True)
@click.option('--body', default='')
@click.option('--base-branch', default=None)
@click.option('--ready', is_flag=True, help='Open ready (not draft).')
@click.option(
    '--no-pr',
    is_flag=True,
    help='Local mode: push the branch only, no GitHub PR.',
)
@click.pass_obj
def _publish_swarm(
    mgr: WorktreeManager,
    swarm_id: str,
    repo_url: str,
    title: str,
    body: str,
    base_branch: str | None,
    ready: bool,
    no_pr: bool,
) -> None:
    """Push task/<swarm-id>; open a draft PR (or --no-pr for local)."""
    click.echo(
        mgr.publish_swarm(
            swarm_id,
            repo_url,
            title=title,
            body=body,
            base_branch=base_branch,
            draft=not ready,
            open_pr=not no_pr,
        )
    )


def main() -> None:
    """Console-script entry point for ``omni-sbx-worktrees``."""
    cli()


if __name__ == '__main__':
    main()
