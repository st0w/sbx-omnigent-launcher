"""
Pushing a node's branch to the publish repository.

The branch is pushed from the hub, under a name of its own, and in
GitHub mode a draft pull request is opened for it.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import click

from sbx_omnigent.base_sync import bring_base_workflows
from sbx_omnigent.github_commands import github_slug, pr_create_command
from sbx_omnigent.safe_names import validate_name

if TYPE_CHECKING:
    from collections.abc import Callable

    from sbx_omnigent.run_git.files import RunFiles
    from sbx_omnigent.run_git.hub import RunHub


class NodePublisher:
    """
    Publishes a node's branch.

    :param run: Command runner, called as ``run(cmd)``.
    :param run_publish: Runs a push or ``gh`` argv as the publish
        identity; see
        :meth:`~sbx_omnigent.publish_auth.PublishIdentity.run_publish`.
    :param default_branch: Base branch a pull request targets by
        default.
    :param files: The run's paths.
    :param hub: The run's hub.
    :param take_back: Makes sure this process can change what VMs
        wrote in a tree; see
        :meth:`~sbx_omnigent.run_git.clone_state.CloneState.take_back`.
    """

    def __init__(
        self,
        *,
        run: Callable[..., str],
        run_publish: Callable[[list[str]], str],
        default_branch: str,
        files: RunFiles,
        hub: RunHub,
        take_back: Callable[[str], None],
    ) -> None:
        self._run = run
        self._run_publish = run_publish
        self._default_branch = default_branch
        self._files = files
        self._hub = hub
        self._take_back = take_back

    def publish_node(
        self,
        run_id: str,
        node_id: str,
        repo_url: str,
        *,
        title: str,
        body: str,
        base_branch: str | None = None,
        remote_branch: str | None = None,
        draft: bool = True,
        open_pr: bool = True,
    ) -> str:
        """
        Push a node's branch to *repo_url* (+ optional draft PR).

        Generalizes
        :meth:`~sbx_omnigent.swarm_worktrees.SwarmWorktrees.publish_swarm`
        to a pipeline node branch: pushes ``pl/<run>/<node>`` from the
        shared hub repo (which holds the node's committed branch) to
        *remote_branch* (default ``pipeline/<run>``), then — in GitHub
        mode — opens a draft PR. Never pushes onto the base branch.

        :param run_id: Pipeline run id.
        :param node_id: The node whose branch to publish (the selected
            winner or final writer).
        :param repo_url: Push target (GitHub URL for a PR, else any
            remote / local path).
        :param title: PR title (GitHub mode).
        :param body: PR body (GitHub mode).
        :param base_branch: PR base; ``None`` uses the default branch.
        :param remote_branch: Destination branch on the remote; ``None``
            uses ``pipeline/<run>``.
        :param draft: Open the PR as a draft (GitHub mode).
        :param open_pr: Open a GitHub PR after the push; ``False`` =
            local mode (push only).
        :returns: The PR URL (GitHub mode) or a push summary (local).
        :raises click.ClickException: On a base collision or git error.
        """
        run_id = validate_name(run_id, 'run id')
        repo = self._files.run_repo(run_id)
        if not os.path.isdir(repo):
            raise click.ClickException(f'no run {run_id!r}: {repo}')
        src = self._hub.node_branch(run_id, node_id)
        base = base_branch or self._default_branch
        dst = remote_branch or f'pipeline/{run_id}'
        if dst == base:
            raise click.ClickException(
                f'refusing to publish onto base branch {base!r}'
            )
        # GitHub refuses a branch whose workflows are older than the
        # base's, from an App that may not change workflows.
        clone = self._files.node_worktree_path(run_id, node_id)
        if os.path.isdir(clone):
            self._take_back(clone)
            bring_base_workflows(
                clone, src, repo_url, base,
                run=self._run, run_publish=self._run_publish,
            )
        self._run_publish(
            [
                'git',
                '-C',
                repo,
                'push',
                repo_url,
                f'{src}:refs/heads/{dst}',
            ]
        )
        if not open_pr:
            return (
                f'Pushed {dst} to {repo_url}. Review and merge it into '
                f'{base} when ready (e.g. `git merge {dst}`).'
            )
        cmd = pr_create_command(
            github_slug(repo_url),
            head=dst,
            base=base,
            title=title,
            body=body,
            draft=draft,
        )
        return self._run_publish(cmd).strip()
