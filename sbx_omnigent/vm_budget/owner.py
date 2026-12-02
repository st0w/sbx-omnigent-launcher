"""
Which process holds a lease, and whether it still runs.

A lease names its process by pid and by the time the kernel started
it, so a pid the kernel has handed to a new process never passes for
the one that took the lease. A runner that crashed then frees what it
held without anyone cleaning up after it.
"""

from __future__ import annotations

import os

from pydantic import BaseModel, ConfigDict, Field, StrictInt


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


def alive(owner: Owner) -> bool:
    """
    Whether *owner* still runs.

    :param owner: A lease's process.
    :returns: Whether a process with its pid runs and started when it
        did.
    """
    return start_time(owner.pid) == owner.start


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
            text = fh.read()
    except (OSError, ValueError):
        return None
    # The command name (field 2) is in parentheses and may hold spaces
    # or parentheses itself, so count fields from the last ')'.
    fields = text[text.rfind(')') + 2:].split()
    try:
        return int(fields[19])
    except (IndexError, ValueError):
        return None
