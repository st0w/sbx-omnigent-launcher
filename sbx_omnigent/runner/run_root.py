"""Where a runner keeps a project's runs, mirrors and records.

By default the runner keeps them where the server's user does: a
pipeline's runs under ``<worktree_root>/runs/<pipeline>``, and the repo
mirrors, kept bundles and disk measurements under ``--canonical-root``.
On a host where every runner and the server run as one user, that is
all there is.

A runner per project (an OS user of its own; see "One user or a user
per project" in the README) keeps them under a run root of its
project's own, named by ``--run-root``: its runs under
``<run_root>/runs/<pipeline>`` and, unless ``--canonical-root`` names a
folder inside it, its mirrors and records under
``<run_root>/canonical``. The server's ``sandbox.sbx.run_roots`` names
the same folder for the runner's account, so that its sessions may
mount only there (see :mod:`sbx_omnigent.session_mounts`).

The root is checked before the run starts, because another user who
can change it can change the run: swap a worktree a session mounts,
plant a mirror's hooks, or rewrite a bundle. So it must belong to the
runner's own user, and no user but its owner may write it as
"other". Group write is allowed: the server's user writes the
worktrees a session mounts, and the host setup grants that with a
group or an access-control list, which a mode check cannot read. Every
folder above it must belong to root, the runner's user or the server's
user (the owner of the worktree root), and no group or other may write
it unless it is sticky, as ``/tmp`` is, so the root cannot be renamed
away and replaced.

The root is resolved (``realpath``) first, and every path under it is
built from the resolved one. The server resolves a session's worktree
before it takes over the runner's claim on the VM budget for it, and
matches the two by path: a root given through a link would otherwise
leave every claim untaken (see :mod:`sbx_omnigent.vm_budget.claims`).
"""

from __future__ import annotations

import os
import pwd
import stat
from collections.abc import Callable
from dataclasses import dataclass

import click

from sbx_omnigent.sbx_access.config import within

#: The folder under a run root that holds its mirrors and records when
#: ``--canonical-root`` names none.
CANONICAL_DIR = 'canonical'

#: Reads a path's status without following a final link.
Stat = Callable[[str], os.stat_result]


@dataclass(frozen=True)
class RunHome:
    """
    The two folders a runner keeps its work in.

    :param base: The folder whose ``runs/<pipeline>`` holds the runs:
        the worktree root, or the run root.
    :param canonical_root: The folder holding the repo mirrors, kept
        bundles and disk measurements.
    """

    base: str
    canonical_root: str


def run_home(
    *,
    run_root: str | None,
    canonical_root: str | None,
    worktree_root: str,
    uid: int | None = None,
    lstat: Stat = os.lstat,
) -> RunHome:
    """
    The folders a run keeps its work in, from the runner's options.

    :param run_root: ``--run-root``, or ``None`` for today's layout.
    :param canonical_root: ``--canonical-root``, or ``None``.
    :param worktree_root: ``--worktree-root``: the server's
        ``sbx.worktree_root``.
    :param uid: The runner's user; ``None`` for this process's.
    :param lstat: ``os.lstat``-alike (injected in tests).
    :returns: Where the runs go, and where the mirrors and records go.
    :raises click.UsageError: If neither root names where mirrors go,
        or ``--canonical-root`` lies outside the run root.
    :raises click.ClickException: If the run root is not one this
        runner alone may change.
    """
    if run_root is None:
        if canonical_root is None:
            raise click.UsageError(
                'Missing option --canonical-root (or --run-root, which '
                'keeps the mirrors inside it).'
            )
        return RunHome(worktree_root, canonical_root)
    me = os.geteuid() if uid is None else uid
    root = checked_run_root(run_root, worktree_root, uid=me, lstat=lstat)
    if canonical_root is None:
        return RunHome(root, os.path.join(root, CANONICAL_DIR))
    canonical = os.path.realpath(canonical_root)
    if not within(canonical, root):
        raise click.UsageError(
            f'--canonical-root {canonical_root} lies outside --run-root '
            f'{run_root}: a project keeps its mirrors and records in '
            f'its own run root. Leave --canonical-root out to keep '
            f'them in {os.path.join(root, CANONICAL_DIR)}.'
        )
    return RunHome(root, canonical)


def checked_run_root(
    path: str, worktree_root: str, *, uid: int, lstat: Stat = os.lstat
) -> str:
    """
    Resolve a run root and refuse one another user could change.

    :param path: ``--run-root``.
    :param worktree_root: The server's ``sbx.worktree_root``, whose
        owner is the server's user.
    :param uid: The runner's user.
    :param lstat: ``os.lstat``-alike (injected in tests).
    :returns: The run root, resolved.
    :raises click.ClickException: If it is relative, missing, not a
        folder, holds the worktree root, belongs to another user, or
        may be written as other; or a folder above it may be changed
        by a user other than root, the runner's or the server's.
    """
    if not os.path.isabs(path):
        raise click.ClickException(
            f'--run-root {path} is not an absolute path'
        )
    root = os.path.realpath(path)
    info = _status(root, path, lstat)
    if not stat.S_ISDIR(info.st_mode):
        raise click.ClickException(f'--run-root {path} is not a folder')
    if within(os.path.realpath(worktree_root), root):
        raise click.ClickException(
            f'--run-root {path} holds the worktree root '
            f"{worktree_root}, and with it every project's work"
        )
    if info.st_uid != uid:
        raise click.ClickException(
            f'--run-root {path} belongs to {_name(info.st_uid)}, not '
            f"to this runner's user {_name(uid)}: another user could "
            f"change this project's runs"
        )
    if info.st_mode & stat.S_IWOTH:
        raise click.ClickException(
            f'--run-root {path} may be written by any user; remove '
            f'that (chmod o-w {root})'
        )
    real_root = os.path.realpath(worktree_root)
    server = _status(real_root, worktree_root, lstat).st_uid
    _refuse_open_parents(root, trusted={0, uid, server}, lstat=lstat)
    return root


def _refuse_open_parents(
    root: str, *, trusted: set[int], lstat: Stat
) -> None:
    """
    Refuse a folder above the run root that others could change.

    :param root: The run root, resolved.
    :param trusted: The users who may own a folder above it.
    :param lstat: ``os.lstat``-alike.
    :raises click.ClickException: If one belongs to another user, or
        its group or any user may write it and it is not sticky.
    """
    parent = os.path.dirname(root)
    while True:
        info = _status(parent, parent, lstat)
        if info.st_uid not in trusted:
            raise click.ClickException(
                f'{parent}, above --run-root, belongs to '
                f'{_name(info.st_uid)}, who could replace the run root'
            )
        open_ = info.st_mode & (stat.S_IWGRP | stat.S_IWOTH)
        if open_ and not info.st_mode & stat.S_ISVTX:
            raise click.ClickException(
                f'{parent}, above --run-root, may be written by others '
                f'and is not sticky, so the run root could be replaced'
            )
        if parent == os.path.dirname(parent):
            return
        parent = os.path.dirname(parent)


def _status(path: str, shown: str, lstat: Stat) -> os.stat_result:
    """
    :param path: The path to read.
    :param shown: How to name it in a refusal.
    :param lstat: ``os.lstat``-alike.
    :returns: Its status.
    :raises click.ClickException: If it cannot be read.
    """
    try:
        return lstat(path)
    except OSError as exc:
        raise click.ClickException(
            f'cannot read {shown}: {exc.strerror or exc}'
        ) from exc


def _name(uid: int) -> str:
    """:returns: The user's name, or its number when it has none."""
    try:
        return pwd.getpwuid(uid).pw_name
    except KeyError:
        return f'uid {uid}'
