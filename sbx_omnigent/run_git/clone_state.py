"""
A node clone's state against the hub: dirty, ahead, settled.

What agent VMs wrote is read here, so each check first makes sure
this process can read it (see :meth:`CloneState.take_back`).
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import time
from typing import TYPE_CHECKING

import click

if TYPE_CHECKING:
    from collections.abc import Callable

    from sbx_omnigent.run_git.files import RunFiles
    from sbx_omnigent.run_git.hub import RunHub


class CloneState:
    """
    Reads a node clone's working tree and compares it with the hub.

    :param run: Command runner, called as ``run(cmd)``.
    :param share_tree: Gives this process what agent VMs wrote in a
        tree, before its git reads or changes it; ``None`` when this
        process is the user sbx writes as (see :meth:`take_back`).
    :param files: The run's paths.
    :param hub: The run's hub.
    """

    def __init__(
        self,
        *,
        run: Callable[..., str],
        share_tree: Callable[[str], None] | None,
        files: RunFiles,
        hub: RunHub,
    ) -> None:
        self._run = run
        self._share_tree = share_tree
        self._files = files
        self._hub = hub

    def take_back(self, path: str) -> None:
        """
        Make sure this process can change what VMs wrote in *path*.

        sbx writes as the server's user, so a runner of its own user
        has the sbx service share it first (see
        :mod:`sbx_omnigent.sbx_access.tree_share`).

        :param path: A tree under the run root.
        :raises click.ClickException: If the service cannot share it.
        """
        if self._share_tree is not None and os.path.isdir(path):
            self._share_tree(path)

    def porcelain(self, path: str) -> str:
        """A worktree's ``git status --porcelain`` (``''`` = clean)."""
        return self._run(
            ['git', '-C', path, 'status', '--porcelain']
        ).strip()

    def tree_fingerprint(self, path: str) -> str:
        """
        A digest of a worktree's UNCOMMITTED CONTENT.

        ``git status --porcelain`` names what changed, never how much:
        it prints ``M f.py`` for one edit to a file and for the tenth.
        A writer still rewriting files it had already touched therefore
        looked identical on every poll, and the settle-wait called it
        finished after the stable window.

        Content, not mtime, so a rewrite with the same bytes correctly
        reads as no change. Untracked files are fingerprinted by size
        and mtime instead — they are the agent's new source files, and
        hashing every byte of a build directory on a one-second poll
        would cost more than the wait it serves.

        :param path: The worktree to fingerprint.
        :returns: A hex digest; equal digests mean nothing changed.
        """
        self.take_back(path)
        parts = [self.porcelain(path)]
        with contextlib.suppress(click.ClickException):
            parts.append(self._run(['git', '-C', path, 'diff', 'HEAD']))
        others = ''
        with contextlib.suppress(click.ClickException):
            others = self._run([
                'git', '-C', path, 'ls-files', '--others',
                '--exclude-standard', '-z',
            ])
        for rel in sorted(others.split('\0')):
            if not rel:
                continue
            try:
                stat = os.stat(os.path.join(path, rel))
            except OSError:
                continue  # vanished mid-poll: the next poll sees it
            parts.append(f'{rel}\0{stat.st_size}\0{stat.st_mtime_ns}')
        return hashlib.sha256('\n'.join(parts).encode()).hexdigest()

    def node_ahead_of_hub(self, run_id: str, node_id: str) -> bool:
        """
        Whether a node's clone holds a commit the hub has not seen.

        Agents run ``git commit`` inside their own VM, which leaves the
        clone ahead of the hub with a CLEAN worktree — a state every
        dirtiness check reads as "nothing to do". Everything downstream
        reads the hub, so that work reaches no reviewer, no judge and
        no publish.

        :param run_id: Pipeline run id.
        :param node_id: The node to compare.
        :returns: ``True`` when the clone's HEAD differs from the hub's
            branch tip. ``False`` when either cannot be read — an
            unanswerable question must not trigger a commit.
        """
        path = self._files.node_worktree_path(run_id, node_id)
        if not os.path.isdir(path):
            return False
        self.take_back(path)
        try:
            local = self._run(
                ['git', '-C', path, 'rev-parse', '--verify', '--quiet',
                 'HEAD']
            ).strip()
        except click.ClickException:
            return False
        hub = self._hub.hub_branch_tip(run_id, node_id)
        return bool(local) and bool(hub) and local != hub

    def node_matches_hub(self, run_id: str, node_id: str) -> bool:
        """
        Whether the hub holds everything a node's clone does.

        The bar for deleting a clone (#29), so every doubt answers
        ``False``: no clone, no hub branch, an unreadable HEAD, work
        not committed (untracked files included; ignored build output
        is not work), or a commit the hub never saw.

        :param run_id: Pipeline run id.
        :param node_id: The node whose clone to check.
        :returns: ``True`` only if the clone is clean and its HEAD is
            its branch's tip on the hub.
        """
        path = self._files.node_worktree_path(run_id, node_id)
        if not os.path.isdir(path):
            return False
        self.take_back(path)
        try:
            if self.porcelain(path):
                return False
            local = self._run(
                ['git', '-C', path, 'rev-parse', '--verify', '--quiet',
                 'HEAD']
            ).strip()
        except click.ClickException:
            return False
        hub = self._hub.hub_branch_tip(run_id, node_id)
        return bool(local) and local == hub

    def node_is_dirty(self, run_id: str, node_id: str) -> bool:
        """
        Whether a node's worktree holds work that is not on its branch.

        Includes untracked files: a writer that creates a new source
        file leaves it untracked until it is staged, and that file is
        every bit as much the work as an edit to an existing one.

        :param run_id: Pipeline run id.
        :param node_id: The writer node.
        :returns: ``True`` when the worktree has uncommitted changes.
        """
        path = self._files.node_worktree_path(run_id, node_id)
        if not os.path.isdir(path):
            return False
        self.take_back(path)
        return bool(self.porcelain(path))

    def wait_for_node_settle(
        self,
        run_id: str,
        node_id: str,
        *,
        timeout: float = 300.0,
        stable_window: float = 4.0,
        poll: float = 1.0,
    ) -> None:
        """
        Block until a writer node's worktree has stopped changing.

        A native-TUI writer (agy) reports its turn ``idle`` while its
        file writes are still landing — so committing the instant the
        turn driver returns would capture an empty or partial tree and
        lose the agent's work. The node's clone is a host-mounted path,
        so the orchestrator can watch it directly: poll ``git status``
        and return only once the tree is NON-empty and has been
        unchanged for *stable_window*. An empty tree never satisfies
        that, so a writer still mid-write keeps the wait open up to
        *timeout*; a writer that legitimately changed nothing simply
        waits out *timeout* and the caller then commits a clean (no-op)
        tree. Best-effort — bounded by *timeout*, so it never hangs.

        :param run_id: Pipeline run id.
        :param node_id: The writer node whose worktree to watch.
        :param timeout: Hard cap on the total wait.
        :param stable_window: Seconds the (non-empty) tree must stay
            unchanged before it is considered settled.
        :param poll: Seconds between ``git status`` checks.
        """
        path = self._files.node_worktree_path(run_id, node_id)
        if not os.path.isdir(path):
            return
        deadline = time.monotonic() + timeout
        last = self.tree_fingerprint(path)
        last_change = time.monotonic()
        while time.monotonic() < deadline:
            time.sleep(poll)
            cur = self.tree_fingerprint(path)
            if cur != last:
                last, last_change = cur, time.monotonic()
                continue
            if (
                self.porcelain(path)
                and time.monotonic() - last_change >= stable_window
            ):
                return
