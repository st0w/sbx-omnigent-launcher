"""
Committable files the runner writes into, and reads from, a clone.

The plan of record and the findings ledger travel on the branch, so
they are written into the node's clone for the next commit to take.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import click

if TYPE_CHECKING:
    from collections.abc import Callable


class TrackedFiles:
    """
    Writes and reads tracked files inside a node clone.

    :param take_back: Makes sure this process can change what VMs
        wrote in a tree; see
        :meth:`~sbx_omnigent.run_git.clone_state.CloneState.take_back`.
    """

    def __init__(self, *, take_back: Callable[[str], None]) -> None:
        self._take_back = take_back

    def write_tracked_file(
        self, worktree_path: str, relpath: str, content: str
    ) -> None:
        """
        Write a committable file at a nested path in a node worktree.

        Unlike :func:`~sbx_omnigent.clone_excludes.write_ignored`, the
        file is TRACKED — a later
        :meth:`~sbx_omnigent.run_git.node_clones.NodeClones.commit_node`
        stages and commits it. Used to drop the plan of record
        (``docs/plans/<pipeline>.md``) onto the branch about to be
        published. Parent directories are created. The path must stay
        INSIDE the worktree: an absolute path or one escaping via
        ``..`` is rejected, so a hostile pipeline value cannot write
        elsewhere on the host.

        :param worktree_path: The node's clone directory.
        :param relpath: Repo-relative destination path (may be nested).
        :param content: File contents.
        :raises click.ClickException: If *relpath* is empty, absolute,
            or escapes the worktree.
        """
        if not relpath or os.path.isabs(relpath):
            raise click.ClickException(
                f'tracked-file path must be relative and non-empty: '
                f'{relpath!r}'
            )
        self._take_back(worktree_path)
        root = os.path.realpath(worktree_path)
        full = os.path.realpath(os.path.join(root, relpath))
        if full != root and os.path.commonpath([full, root]) != root:
            raise click.ClickException(
                f'tracked-file path escapes the worktree: {relpath!r}'
            )
        if full == root:
            raise click.ClickException(
                f'tracked-file path must name a file: {relpath!r}'
            )
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, 'w', encoding='utf-8') as fh:
            fh.write(content)

    def read_tracked_file(
        self, worktree_path: str, relpath: str
    ) -> str | None:
        """
        Read a committable file back out of a node worktree.

        The counterpart to :meth:`write_tracked_file`, and it exists for
        one reason: the findings ledger is APPEND-ONLY. It is a
        human-edited artifact — a person annotates status and reasoning
        on it — so the runner must read what is already on the
        branch and add to it, never regenerate it. A writer that
        rebuilt the document each run would clobber the very
        annotations it exists to hold.

        Same path guards as the write side: an absolute path, or one
        escaping the worktree via ``..``, is refused rather than
        read, so a hostile value cannot read arbitrary host files.

        :param worktree_path: The node's clone directory.
        :param relpath: Repo-relative path to read.
        :returns: The file's contents, or ``None`` when it does
            not exist — a first run has no ledger yet, and that is
            not an error.
        :raises click.ClickException: If *relpath* is empty,
            absolute, or escapes the worktree.
        """
        if not relpath or os.path.isabs(relpath):
            raise click.ClickException(
                f'tracked-file path must be relative and non-empty: '
                f'{relpath!r}'
            )
        self._take_back(worktree_path)
        root = os.path.realpath(worktree_path)
        full = os.path.realpath(os.path.join(root, relpath))
        if full != root and os.path.commonpath([full, root]) != root:
            raise click.ClickException(
                f'tracked-file path escapes the worktree: {relpath!r}'
            )
        try:
            with open(full, encoding='utf-8') as fh:
                return fh.read()
        except (FileNotFoundError, NotADirectoryError, IsADirectoryError):
            return None
