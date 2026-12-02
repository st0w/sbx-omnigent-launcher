"""
Memory sizes: sbx's notation, the host's memory, and sbx's default.

A VM is charged the memory sbx gives it, which is its ``--memory``
value, or sbx's own default when it has none. Both are limits, not
use: a guest that touches less still holds its limit as far as the
budget is concerned, so the budget can never be overcommitted by a
guest that grows.
"""

from __future__ import annotations

import re

#: One mebibyte.
MIB = 1024 * 1024

#: One gibibyte.
GIB = 1024 * MIB

#: A size in sbx's notation: digits and a binary unit, e.g. ``8g``.
#: ``sbx create --help`` names the units binary. A bare number is
#: refused: what sbx makes of one is not documented, and a size the
#: budget cannot read must not be charged as a guess.
_SIZE = re.compile(r'(\d{1,9})([kmgt])', re.IGNORECASE)

#: Bytes per unit.
_UNITS = {'k': 1024, 'm': MIB, 'g': GIB, 't': 1024 * GIB}

#: sbx's smallest VM, and its largest default (``sbx create --help``,
#: sbx v0.46.0).
_SBX_MIN = 512 * MIB
_SBX_DEFAULT_MAX = 32 * GIB


def parse(text: str) -> int:
    """
    Read a size in sbx's notation.

    :param text: E.g. ``"6g"`` or ``"512m"``.
    :returns: The size in bytes.
    :raises ValueError: If *text* is not digits and one of ``k``,
        ``m``, ``g`` or ``t``, or is zero.
    """
    match = _SIZE.fullmatch(text.strip())
    if match is None:
        raise ValueError(
            f"{text!r} is not a memory size like '6g' or '512m'"
        )
    size = int(match.group(1)) * _UNITS[match.group(2).lower()]
    if size == 0:
        raise ValueError(f'{text!r} is not a memory size above zero')
    return size


def host_memory(meminfo: str = '/proc/meminfo') -> int:
    """
    The host's memory, as the kernel reports it.

    :param meminfo: The kernel's memory report.
    :returns: ``MemTotal`` in bytes.
    :raises ValueError: If the report has no ``MemTotal`` in kB.
    :raises OSError: If the report cannot be read.
    """
    with open(meminfo, encoding='ascii') as fh:
        for line in fh:
            match = re.fullmatch(r'MemTotal:\s+(\d+) kB\s*', line)
            if match is not None:
                return int(match.group(1)) * 1024
    raise ValueError(f'{meminfo} reports no MemTotal')


def sbx_default(host: int) -> int:
    """
    The memory sbx gives a VM created without ``--memory``.

    Half the host's memory, kept between 512 MiB and 32 GiB.

    :param host: The host's memory in bytes.
    :returns: The VM's memory in bytes.
    """
    return min(max(host // 2, _SBX_MIN), _SBX_DEFAULT_MAX)


def charge(memory: str | None, host: int) -> int:
    """
    What one VM is charged against the budget.

    :param memory: Its ``--memory`` value, or ``None`` when it is
        created without one.
    :param host: The host's memory in bytes.
    :returns: The VM's memory in bytes.
    :raises ValueError: If *memory* is not a size in sbx's notation.
    """
    return sbx_default(host) if memory is None else parse(memory)


def gib(size: int) -> str:
    """
    A size for a log line.

    :param size: Bytes.
    :returns: E.g. ``"6.0 GiB"``.
    """
    return f'{size / GIB:.1f} GiB'
