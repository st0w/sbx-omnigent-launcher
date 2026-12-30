"""
Removing node clones and whole runs, only ever under the root.

Every deletion the runner makes goes through
:meth:`RunDisposal.remove_under_root`, which refuses a path that
resolves outside the worktree root.
"""

from __future__ import annotations

import os
import shutil
from typing import TYPE_CHECKING

import click

from sbx_omnigent.safe_names import validate_name

if TYPE_CHECKING:
    from collections.abc import Callable

    from sbx_omnigent.run_git.files import RunFiles


class RunDisposal:
    """
    Deletes clones and runs under the worktree root.

    :param worktree_root: Host dir holding every run's folder.
    :param files: The run's paths.
    :param take_back: Makes sure this process can change what VMs
        wrote in a tree; see
        :meth:`~sbx_omnigent.run_git.clone_state.CloneState.take_back`.
    """

    def __init__(
        self,
        *,
        worktree_root: str,
        files: RunFiles,
        take_back: Callable[[str], None],
    ) -> None:
        self._worktree_root = worktree_root
        self._files = files
        self._take_back = take_back

    def remove_under_root(self, path: str) -> None:
        """
        Delete *path*, refusing anything outside ``worktree_root``.

        :param path: Directory to remove.
        :raises click.ClickException: If it resolves outside the root.
        """
        root = os.path.realpath(self._worktree_root)
        real = os.path.realpath(path)
        if real != path and not real.startswith(root + os.sep):
            raise click.ClickException(
                f'refusing to remove {path!r}: resolves outside {root!r}'
            )
        if os.path.isdir(path):
            self._take_back(path)
            shutil.rmtree(path)

    def dispose_node_worktrees(
        self, run_id: str, node_ids: list[str]
    ) -> int:
        """
        Remove the named node clones; their BRANCHES are untouched.

        A published chunk's clones are dead weight: every writer's tree
        is committed to a hub branch and pushed, the next chunk seeds
        from the hub rather than from any clone, and a resume skips a
        completed chunk wholesale. Keeping them makes disk cost
        CUMULATIVE across a campaign — 2.2-26 GB per writer node for a
        compiled language, which is what ran a host out of space two
        modules into a six-module run.

        Names are passed explicitly rather than matched by prefix: chunk
        ids ``core`` and ``core-extra`` share one, so a prefix sweep
        would delete a later chunk's live worktrees.

        :param run_id: Pipeline run id.
        :param node_ids: Node ids whose clones to remove; unknown or
            already-gone names are skipped.
        :returns: How many clones were removed.
        """
        removed = 0
        for node_id in node_ids:
            path = os.path.join(
                self._files.nodes_dir(run_id),
                validate_name(node_id, 'node id'),
            )
            if not os.path.isdir(path):
                continue
            try:
                self.remove_under_root(path)
            except click.ClickException:
                continue
            removed += 1
        return removed

    def dispose_run(self, run_id: str) -> None:
        """
        Remove an entire pipeline run (all node clones + hub clone).

        Only a path strictly under ``worktree_root`` is removed, so a
        crafted id can never delete elsewhere.

        :param run_id: Pipeline run id.
        :raises click.ClickException: If the resolved path escapes the
            root.
        """
        self.remove_under_root(self._files.run_dir(run_id))
