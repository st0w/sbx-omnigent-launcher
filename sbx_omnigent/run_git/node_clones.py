"""
A writer node's clone, from cut to commit.

The untrusted writer VM only edits files; the host cuts its clone,
moves it onto an upstream's tip, merges branches into it and turns
its tree into a commit on the hub.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import click

from sbx_omnigent.clone_excludes import (
    exclude_leftovers,
    leftover_line,
    leftover_writes,
)
from sbx_omnigent.node_rewrites import integrate_rewrite

if TYPE_CHECKING:
    from collections.abc import Callable

    from sbx_omnigent.run_git.files import RunFiles
    from sbx_omnigent.run_git.hub import RunHub


class NodeClones:
    """
    Cuts, reseeds, merges and commits a node's clone.

    :param run: Command runner, called as ``run(cmd)``.
    :param default_branch: Base branch a node with no upstream is cut
        from.
    :param files: The run's paths.
    :param hub: The run's hub.
    :param take_back: Makes sure this process can change what VMs
        wrote in a tree; see
        :meth:`~sbx_omnigent.run_git.clone_state.CloneState.take_back`.
    :param remove_under_root: Deletes a tree under the worktree root;
        see
        :meth:`~sbx_omnigent.run_git.disposal.RunDisposal.remove_under_root`.
    """

    def __init__(
        self,
        *,
        run: Callable[..., str],
        default_branch: str,
        files: RunFiles,
        hub: RunHub,
        take_back: Callable[[str], None],
        remove_under_root: Callable[[str], None],
    ) -> None:
        self._run = run
        self._default_branch = default_branch
        self._files = files
        self._hub = hub
        self._take_back = take_back
        self._remove_under_root = remove_under_root

    def create_node_worktree(
        self,
        run_id: str,
        node_id: str,
        *,
        from_node: str | None = None,
        base_branch: str | None = None,
        replace: bool = False,
    ) -> str:
        """
        Create an isolated, self-contained clone + branch for one node.

        Each node is a standalone ``git clone`` of the run's hub repo (a
        full ``.git`` DIRECTORY, hardlinked objects), so git works
        normally inside the node's microVM mount — unlike a linked
        ``git worktree``, whose ``.git`` file points at the hub's path
        that is not mounted into the VM. The branch is seeded from
        *from_node*'s branch (inheritance) or ``origin/<base>``, then
        pushed back to the hub so downstream nodes can inherit it and
        publish/judge can find it even before any commit.

        :param run_id: Pipeline run id.
        :param node_id: This node's id (clone dir + branch tail).
        :param from_node: Upstream node whose branch seeds this one, or
            ``None`` to cut from the base branch. Its branch must be on
            the hub already (it was created + committed).
        :param base_branch: Base (used when *from_node* is ``None``);
            ``None`` uses the manager default.
        :param replace: Discard a stale clone of this node from an
            earlier attempt and re-cut it (resume). When that attempt
            left a branch behind, the new clone starts from THAT branch,
            so partial work is inherited rather than thrown away.
        :returns: The node's clone path.
        :raises click.ClickException: On a missing run or git error.
        """
        repo = self._files.run_repo(run_id)
        if not os.path.isdir(repo):
            raise click.ClickException(
                f'no run {run_id!r}; call create_run first'
            )
        path = self._files.node_worktree_path(run_id, node_id)
        if os.path.exists(path):
            if not replace:
                raise click.ClickException(f'node worktree exists: {path}')
            self._remove_under_root(path)
        branch = self._hub.node_branch(run_id, node_id)
        stale = (
            replace
            and from_node is not None
            and self._hub.node_branch_exists(run_id, node_id)
            and not self._hub.branch_contains(
                run_id, node_id, ancestor=from_node
            )
        )
        if stale and from_node is not None:
            # The node's own branch PREDATES its seed, so inheriting it
            # would drop everything the seed carries — for a competing
            # writer, the frozen test suite it is supposed to be held
            # to. A writer pre-warmed during planning is cut while its
            # seed is still at base, so this is what a resume finds
            # whenever the run ended before that writer was driven.
            #
            # The seed wins. Whatever the old branch held was written
            # against a contract that no longer applies, and the
            # alternative is a candidate the judge cannot compare.
            click.echo(
                f'[worktree] {node_id}: its branch does not contain '
                f'{from_node!r}, so it predates the contract it builds '
                f'against — re-cutting from {from_node!r} instead of '
                f'inheriting it.'
            )
            start = f'origin/{self._hub.node_branch(run_id, from_node)}'
        elif replace and self._hub.node_branch_exists(run_id, node_id):
            # Resuming a node that already ran: its branch may carry a
            # partial commit from the attempt that failed. Cut from that
            # branch so the agent picks up its own prior work instead of
            # starting the stage over from the seed.
            start = f'origin/{branch}'
        elif from_node is not None:
            start = f'origin/{self._hub.node_branch(run_id, from_node)}'
        else:
            start = f'origin/{base_branch or self._default_branch}'
        os.makedirs(self._files.nodes_dir(run_id), exist_ok=True)
        # A standalone clone (local, hardlinked objects) gives the node
        # its own real .git so git works inside the mounted VM.
        self._run(['git', 'clone', '--no-checkout', repo, path])
        self._run(['git', '-C', path, 'checkout', '-B', branch, start])
        exclude_leftovers(path)
        # Register the branch on the hub so downstream inheritance,
        # judge comparison, and publish can see it before any commit.
        # A replaced node force-pushes: it is re-cutting a branch only
        # it owns, and the discarded tip is the failed attempt's.
        push = ['git', '-C', path, 'push', 'origin', branch]
        self._run([*push, '--force'] if replace else push)
        return path

    def reseed_node_worktree(
        self, run_id: str, node_id: str, from_node: str
    ) -> str:
        """
        Move a pre-warmed node's branch + tree onto an upstream's tip.

        Pre-warming boots a downstream writer's VM during planning, when
        its ``from`` upstream is still at base — so the node's clone
        is seeded from the upstream's BASE. Once the upstream node
        actually commits, this fetches that commit and ``reset --hard``s
        the node's branch (and its host-mounted working tree) onto the
        upstream tip, so the already-booted VM sees the upstream's files
        before it is driven. The node keeps its own branch name and
        commits fast-forward on the upstream (exactly one ahead), just
        like a node freshly cut from the committed upstream.

        :param run_id: Pipeline run id.
        :param node_id: The pre-warmed node to reseed.
        :param from_node: Upstream writer node whose committed branch
            tip the node is reseeded onto.
        :returns: The node's clone path.
        :raises click.ClickException: On a missing clone or git error.
        """
        path = self._files.node_worktree_path(run_id, node_id)
        if not os.path.isdir(path):
            raise click.ClickException(
                f'no worktree for node {node_id!r}: {path}'
            )
        self._take_back(path)
        upstream = self._hub.node_branch(run_id, from_node)
        self._run(['git', '-C', path, 'fetch', 'origin', upstream])
        self._run(
            ['git', '-C', path, 'reset', '--hard', f'origin/{upstream}']
        )
        return path

    def commit_node(
        self,
        run_id: str,
        node_id: str,
        *,
        message: str,
        author: str | None = None,
        committer_name: str = 'pipeline-orchestrator',
        committer_email: str = 'pipeline@localhost',
    ) -> bool:
        """
        Commit a node's clone onto its branch, then push to the hub.

        Mirrors
        :meth:`~sbx_omnigent.swarm_worktrees.SwarmWorktrees.commit_worktree`
        for a pipeline node's isolated clone: the untrusted writer VM
        only edits files; the host turns the approved tree into a
        commit on ``pl/<run>/<node>`` and pushes it to the shared hub
        so downstream nodes inherit it and publish/judge see the
        committed branch.

        :param run_id: Pipeline run id.
        :param node_id: The writer node.
        :param message: Commit message.
        :param author: Optional ``"Name <email>"`` commit author (the
            writer agent), or ``None``.
        :param committer_name: Committer name.
        :param committer_email: Committer email.
        :returns: ``True`` if the HUB's branch advanced — whether the
            commit came from here or from the agent itself.
        :raises click.ClickException: On missing clone or git error.
        """
        path = self._files.node_worktree_path(run_id, node_id)
        if not os.path.isdir(path):
            raise click.ClickException(
                f'no worktree for node {node_id!r}: {path}'
            )
        self._take_back(path)
        # Before the status: a clone made before a pattern was added.
        exclude_leftovers(path)
        for rel in leftover_writes(self._run, path):
            click.echo(leftover_line(node_id, rel))
        branch = self._hub.node_branch(run_id, node_id)
        before = self._hub.hub_branch_tip(run_id, node_id)
        status = self._run(['git', '-C', path, 'status', '--porcelain'])
        if status.strip():
            self._run(['git', '-C', path, 'add', '-A'])
            cmd = [
                'git',
                '-C',
                path,
                '-c',
                f'user.name={committer_name}',
                '-c',
                f'user.email={committer_email}',
                'commit',
                '-m',
                message,
            ]
            if author is not None:
                cmd += ['--author', author]
            self._run(cmd)
        # Push UNCONDITIONALLY — not only when this method committed.
        # Agents run `git commit` inside their own VM, and when one has
        # already committed everything the tree is clean here, so the
        # early return skipped the push: the work stayed in the node's
        # clone and never reached the hub. Everything downstream reads
        # the HUB — the no-op guard diffs it, the judge clones it,
        # publish pushes from it — so the branch silently looked
        # untouched. Observed live: a refactor agent committed a real
        # 248/281-line change plus a build fix, and the guard, diffing
        # the hub, reported "changed 0 file(s)" three times and failed
        # the run over work sitting on disk the whole time. A push with
        # nothing to send is a cheap no-op.
        if before is not None:
            integrate_rewrite(
                self._run,
                path,
                node_id,
                hub_tip=before,
                identity=(committer_name, committer_email),
            )
        self._run(['git', '-C', path, 'push', 'origin', branch])
        return self._hub.hub_branch_tip(run_id, node_id) != before

    def merge_node_into(
        self,
        run_id: str,
        *,
        source_node: str,
        target_node: str,
        message: str | None = None,
    ) -> None:
        """
        Merge one node's branch into another node's branch.

        For a DAG join (orchestrator combines independent branches).
        Runs in *target_node*'s clone: fetches the hub, merges the
        source node's branch, and pushes the result back to the hub.

        :param run_id: Pipeline run id.
        :param source_node: Node whose branch is merged in (must already
            be on the hub).
        :param target_node: Node whose branch receives the merge (its
            clone must exist).
        :param message: Merge commit message; ``None`` uses git default.
        :raises click.ClickException: On a missing clone or a merge
            conflict (git's output is surfaced).
        """
        path = self._files.node_worktree_path(run_id, target_node)
        if not os.path.isdir(path):
            raise click.ClickException(
                f'no worktree for node {target_node!r}: {path}'
            )
        self._take_back(path)
        self._run(['git', '-C', path, 'fetch', 'origin'])
        cmd = [
            'git',
            '-C',
            path,
            '-c',
            'user.name=pipeline-orchestrator',
            '-c',
            'user.email=pipeline@localhost',
            'merge',
            '--no-ff',
        ]
        if message is not None:
            cmd += ['-m', message]
        cmd.append(f'origin/{self._hub.node_branch(run_id, source_node)}')
        self._run(cmd)
        self._run(
            [
                'git',
                '-C',
                path,
                'push',
                'origin',
                self._hub.node_branch(run_id, target_node),
            ]
        )
