"""
The one lock every read and write of the budget's folder is made under.

``flock`` on a file in the folder, so two processes, or two threads of
the server, never both take the last room: neither the last memory a
VM is charged (see :mod:`sbx_omnigent.vm_budget.ledger`) nor the last
disk a run sets aside (see :mod:`sbx_omnigent.vm_budget.disk`).
"""

from __future__ import annotations

import contextlib
import fcntl
import os
from collections.abc import Iterator

from sbx_omnigent.vm_budget import record

#: The lock file, in the budget's folder.
LOCK = 'lock'


@contextlib.contextmanager
def locked(worktree_root: str) -> Iterator[str]:
    """
    Hold the budget's lock.

    :param worktree_root: ``sbx.worktree_root``, where the server
        published the budget.
    :returns: The budget's folder, checked safe.
    :raises BudgetError: If the folder is missing or not safe.
    """
    folder = record.folder(worktree_root)
    flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC
    fd = os.open(os.path.join(folder, LOCK), flags, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield folder
    finally:
        os.close(fd)
