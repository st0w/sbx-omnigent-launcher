"""
The one lock every read and write of the budget's folder is made under.

``flock`` on a file in the folder, so two processes, or two threads of
the server, never both take the last room: neither the last memory a
VM is charged (see :mod:`sbx_omnigent.vm_budget.ledger`) nor the last
disk a run sets aside (see :mod:`sbx_omnigent.vm_budget.disk`).

The folder's owner, the server's user, makes the lock file, readable
by the folder's group. A runner of another user opens it read-only:
``flock`` needs only an open file, and that runner must not be able to
replace it, which would let two processes each hold a lock of their
own.
"""

from __future__ import annotations

import contextlib
import fcntl
import os
import stat
from collections.abc import Iterator

from sbx_omnigent.vm_budget import record
from sbx_omnigent.vm_budget.record import BudgetError

#: The lock file, in the budget's folder.
LOCK = 'lock'

#: The lock file's mode: the group opens it to lock.
_MODE = 0o640


@contextlib.contextmanager
def locked(worktree_root: str, *, uid: int | None = None) -> Iterator[str]:
    """
    Hold the budget's lock.

    :param worktree_root: ``sbx.worktree_root``, where the server
        published the budget.
    :param uid: The user taking it; ``None`` for this process's.
    :returns: The budget's folder, checked safe.
    :raises BudgetError: If the folder is missing or not safe, or the
        lock file is missing (for a user other than the folder's
        owner) or not the owner's regular file.
    """
    me = os.geteuid() if uid is None else uid
    folder = record.folder(worktree_root, uid=me)
    owner = os.lstat(folder).st_uid
    fd = _open(os.path.join(folder, LOCK), owner, mine=owner == me)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield folder
    finally:
        os.close(fd)


def _open(path: str, owner: int, *, mine: bool) -> int:
    """
    Open the lock file, never through a link.

    :param path: The lock file.
    :param owner: The folder's owner, who must own it.
    :param mine: Whether this user owns the folder, and so may make
        the lock file.
    :returns: An open descriptor.
    :raises BudgetError: If it is missing and this user may not make
        it, or it is not the owner's regular file.
    :raises OSError: If it is a link, or cannot be opened.
    """
    flags = os.O_NOFOLLOW | os.O_CLOEXEC
    try:
        if mine:
            fd = os.open(path, flags | os.O_RDWR | os.O_CREAT, _MODE)
        else:
            fd = os.open(path, flags | os.O_RDONLY)
    except FileNotFoundError:
        raise BudgetError(
            f'{path} does not exist. Restart the server (omni-sbx '
            f'server) so it makes it.'
        ) from None
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_uid != owner:
        os.close(fd)
        raise BudgetError(
            f'{path} must be a regular file owned by uid {owner}'
        )
    if mine and info.st_mode & 0o777 != _MODE:
        os.fchmod(fd, _MODE)
    return fd
