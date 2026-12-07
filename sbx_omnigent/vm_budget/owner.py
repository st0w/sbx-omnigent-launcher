"""
Which process holds a lease, and whether it still runs.

A lease names its process by pid and by the time the kernel started
it, so a pid the kernel has handed to a new process never passes for
the one that took the lease. A runner that crashed then frees what it
held without anyone cleaning up after it.

A record filed under one user's subfolder (see
:mod:`sbx_omnigent.vm_budget.folders`) lives only while its process
runs as that user. Otherwise a user could name another user's process,
one that never ends, and hold room for as long as that process runs.

A reader that cannot see other users' processes (``/proc`` mounted with
``hidepid``, or a unit with ``ProtectProc=``) would find every one of
their records ended and stop counting them, so it refuses instead.
"""

from __future__ import annotations

import os

from pydantic import BaseModel, ConfigDict, Field, StrictInt

from sbx_omnigent.vm_budget.record import BudgetError


class Owner(BaseModel):
    """
    One process on this host.

    :param pid: Its process id.
    :param start: When it started, in clock ticks since boot (field 22
        of ``/proc/<pid>/stat``).
    """

    model_config = ConfigDict(frozen=True, extra='forbid')

    pid: StrictInt = Field(gt=0)
    start: StrictInt = Field(ge=0)


def current() -> Owner:
    """
    This process.

    :returns: Its identity.
    :raises OSError: If the kernel's record of it cannot be read.
    """
    pid = os.getpid()
    start = start_time(pid)
    if start is None:
        raise OSError(f'cannot read /proc/{pid}/stat')
    return Owner(pid=pid, start=start)


def alive(owner: Owner, uid: int, *, proc: str = '/proc') -> bool:
    """
    Whether *owner* still runs, as *uid*.

    Both are read through one open handle on the process's folder,
    which stays bound to that process: a pid handed to a new process
    between the two reads fails them rather than answer for it.

    :param owner: A record's process.
    :param uid: The user whose subfolder holds the record.
    :param proc: The kernel's process folder.
    :returns: Whether a process with its pid runs, started when it
        did, and runs as *uid* (its effective uid).
    :raises BudgetError: If the record is another user's and this
        process cannot see other users' processes.
    """
    if uid != os.geteuid() and not sees_others(proc):
        raise BudgetError(
            f"this process cannot see other users' processes in {proc} "
            f'(mounted with hidepid, or a unit with ProtectProc=), so '
            f'it cannot tell whether their VMs and runs still hold '
            f'room. Run it where every process is visible.'
        )
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC
    try:
        folder = os.open(f'{proc}/{owner.pid}', flags)
    except OSError:
        return False
    try:
        start = _start(_read(folder, 'stat'))
        euid = _effective_uid(_read(folder, 'status'))
    finally:
        os.close(folder)
    return start == owner.start and euid == uid


def sees_others(proc: str = '/proc') -> bool:
    """
    Whether this process can see other users' processes.

    Process 1 runs as root, so it is hidden whenever others are.

    :param proc: The kernel's process folder.
    :returns: Whether process 1's record can be read.
    """
    return start_time(1, proc) is not None


def start_time(pid: int, proc: str = '/proc') -> int | None:
    """
    When a process started.

    :param pid: Its process id.
    :param proc: The kernel's process folder.
    :returns: Clock ticks since boot, or ``None`` when no such process
        runs or its record cannot be read.
    """
    try:
        with open(f'{proc}/{pid}/stat', encoding='ascii') as fh:
            return _start(fh.read())
    except (OSError, ValueError):
        return None


def _read(folder: int, name: str) -> str:
    """
    Read one file of a process's folder.

    :param folder: An open handle on the folder.
    :param name: The file.
    :returns: Its text, or ``''`` when it cannot be read (the process
        has ended).
    """
    try:
        fd = os.open(name, os.O_RDONLY | os.O_CLOEXEC, dir_fd=folder)
    except OSError:
        return ''
    try:
        with os.fdopen(fd, encoding='ascii') as fh:
            return fh.read()
    except (OSError, ValueError):
        return ''


def _start(text: str) -> int | None:
    """
    The start time in a ``stat`` record.

    :param text: The record.
    :returns: Field 22, or ``None`` when it cannot be read.
    """
    # The command name (field 2) is in parentheses and may hold spaces
    # or parentheses itself, so count fields from the last ')'.
    fields = text[text.rfind(')') + 2:].split()
    try:
        return int(fields[19])
    except (IndexError, ValueError):
        return None


def _effective_uid(text: str) -> int | None:
    """
    The effective uid in a ``status`` record.

    :param text: The record.
    :returns: The second field of its ``Uid:`` line, or ``None`` when
        there is none.
    """
    for line in text.splitlines():
        if line.startswith('Uid:'):
            fields = line.split()
            try:
                return int(fields[2])
            except (IndexError, ValueError):
                return None
    return None
