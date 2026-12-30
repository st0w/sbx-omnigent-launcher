"""
The read-only trees reviewers and judges mount.

A reader never mounts a writer's live clone: each gets a fresh clone
of the hub at the commit it is to read.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import click

from sbx_omnigent.safe_names import validate_name

if TYPE_CHECKING:
    from collections.abc import Callable

    from sbx_omnigent.run_git.files import RunFiles
    from sbx_omnigent.run_git.hub import RunHub


class ReaderTrees:
    """
    Cuts review snapshots and judge comparison trees.

    :param run: Command runner, called as ``run(cmd)``.
    :param files: The run's paths.
    :param hub: The run's hub.
    :param remove_under_root: Deletes a tree under the worktree root;
        see
        :meth:`~sbx_omnigent.run_git.disposal.RunDisposal.remove_under_root`.
    """

    def __init__(
        self,
        *,
        run: Callable[..., str],
        files: RunFiles,
        hub: RunHub,
        remove_under_root: Callable[[str], None],
    ) -> None:
        self._run = run
        self._files = files
        self._hub = hub
        self._remove_under_root = remove_under_root

    def create_review_snapshot(
        self, run_id: str, node_id: str, *, label: str
    ) -> str:
        """
        Cut a throwaway clone of a node's branch for one review round.

        Reviewers used to mount the writer's own clone ``:ro``. That
        directory is live: a native-terminal writer keeps writing after
        its turn reports idle, and a writer a review can loop back to
        keeps its session, so the tree could change under a reviewer
        mid-verdict. Two reviewers of one branch returned opposite
        verdicts minutes apart for exactly that reason.

        A snapshot fixes what a round is reviewing, and fixes it at the
        same commit the judge will clone, so review and judgement stop
        disagreeing about what a candidate even is.

        Source only: a local clone of the hub with hardlinked objects
        and no build cache. Reviewers build into their own VM's disk
        anyway, so this costs the same as the judge's comparison tree
        rather than a writer's.

        :param run_id: Pipeline run id.
        :param node_id: The writer node whose branch to snapshot.
        :param label: Snapshot directory name, unique per round.
        :returns: The snapshot path, for mounting ``:ro``.
        :raises click.ClickException: On a missing run or git error.
        """
        repo = self._files.run_repo(run_id)
        if not os.path.isdir(repo):
            raise click.ClickException(f'no run {run_id!r}')
        path = os.path.join(
            self._files.nodes_dir(run_id),
            validate_name(label, 'snapshot label'),
        )
        if os.path.exists(path):
            self._remove_under_root(path)
        os.makedirs(self._files.nodes_dir(run_id), exist_ok=True)
        branch = self._hub.node_branch(run_id, node_id)
        self._run(['git', 'clone', '--no-checkout', repo, path])
        self._run(['git', '-C', path, 'checkout', branch])
        return path

    def create_judge_worktree(
        self,
        run_id: str,
        judge_id: str,
        candidate_nodes: list[str],
        *,
        replace: bool = False,
    ) -> str:
        """
        Build a read-only comparison tree for a judge node.

        Creates ``<run>/nodes/<judge_id>/`` with one self-contained
        clone per candidate, in a subdir named for the candidate node,
        so a judge mounts the parent ``:ro`` and reads ``./<cand>`` for
        every competing implementation. Each subdir is a standalone
        clone (own ``.git`` DIRECTORY) so git works inside the judge's
        VM — a linked worktree's ``.git`` pointer would be broken there.

        :param run_id: Pipeline run id.
        :param judge_id: The judge node's id (the parent dir).
        :param candidate_nodes: Competing writer node ids to compare
            (each already committed + pushed to the hub).
        :returns: The judge's parent directory (the mount root).
        :raises click.ClickException: On a missing run or git error.
        """
        repo = self._files.run_repo(run_id)
        if not os.path.isdir(repo):
            raise click.ClickException(f'no run {run_id!r}')
        parent = self._files.node_worktree_path(run_id, judge_id)
        if os.path.exists(parent):
            if not replace:
                raise click.ClickException(
                    f'judge worktree exists: {parent}'
                )
            self._remove_under_root(parent)
        os.makedirs(parent, exist_ok=True)
        for cand in candidate_nodes:
            cand = validate_name(cand, 'node id')
            sub = os.path.join(parent, cand)
            branch = self._hub.node_branch(run_id, cand)
            self._run(['git', 'clone', '--no-checkout', repo, sub])
            self._run(['git', '-C', sub, 'checkout', branch])
        return parent
