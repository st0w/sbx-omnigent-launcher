"""
The budget the server publishes, and the folder it lives in.

Only the server reads the sandbox config (``sandbox.sbx.memory`` and
``sandbox.sbx.vm_memory_reserve``), once at startup. It works out the
budget and writes it to :data:`RECORD` in :data:`FOLDER`, at the top of
``sbx.worktree_root``, which every runner's ``--worktree-root`` already
equals (see :mod:`sbx_omnigent.egress`). The folder also holds every
VM's lease (see :mod:`sbx_omnigent.vm_budget.ledger`) and every run's
disk reservation (see :mod:`sbx_omnigent.vm_budget.disk`). It is never
mounted into a VM: only directories under ``nodes/`` of a run are.
"""

from __future__ import annotations

import os
import stat
import tempfile
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt

from sbx_omnigent.vm_budget import sizes

#: The folder, in ``sbx.worktree_root``.
FOLDER = '.sbx-omnigent-vms'

#: The budget's file, in :data:`FOLDER`.
RECORD = 'budget.json'

#: Kept back from the VMs when the server config sets no reserve: the
#: host itself, the server, the runners, and the sbx daemon. Measured
#: on a 64 GB host during a campaign's review peak: 27 GB in use with
#: 26 GB of it in VMs.
DEFAULT_RESERVE = '8g'


class BudgetError(Exception):
    """The budget cannot be read, or its folder is not safe to use."""


class Budget(BaseModel):
    """
    The memory every VM on the host is admitted against.

    :param version: The record's format; bumped when its shape changes.
    :param budget: Bytes all VMs together may hold: the host's memory
        less the reserve.
    :param session_vm: Bytes one agent session's VM is charged, from
        ``sandbox.sbx.memory`` or sbx's default.
    """

    model_config = ConfigDict(frozen=True, extra='forbid')

    version: Literal[1] = 1
    budget: StrictInt = Field(gt=0)
    session_vm: StrictInt = Field(gt=0)


def for_server(
    *, host: int, reserve: str | None, memory: str | None
) -> Budget:
    """
    The budget for a server's sandbox config.

    :param host: The host's memory in bytes.
    :param reserve: ``sandbox.sbx.vm_memory_reserve``, or ``None`` for
        :data:`DEFAULT_RESERVE`.
    :param memory: ``sandbox.sbx.memory``, or ``None`` for sbx's
        default.
    :returns: The budget.
    :raises ValueError: If a size cannot be read, or the budget cannot
        hold even one session VM.
    """
    held = sizes.parse(DEFAULT_RESERVE if reserve is None else reserve)
    session_vm = sizes.charge(memory, host)
    budget = host - held
    if budget < session_vm:
        raise ValueError(
            f'the host has {sizes.gib(host)}; less a reserve of '
            f'{sizes.gib(held)} that leaves {sizes.gib(max(budget, 0))} '
            f'for VMs, which cannot hold one session VM of '
            f'{sizes.gib(session_vm)}. Lower '
            f"'sandbox.sbx.vm_memory_reserve' or 'sandbox.sbx.memory'."
        )
    return Budget(budget=budget, session_vm=session_vm)


def folder(worktree_root: str, *, create: bool = False) -> str:
    """
    The budget's folder, checked safe to trust.

    It must be a real directory, not a link, owned by this user and
    writable by no one else: what it holds decides how many VMs start.

    :param worktree_root: ``sbx.worktree_root``.
    :param create: Make it (owner-only) when it does not exist.
    :returns: Its path.
    :raises BudgetError: If it is missing (and not created), or not
        safe.
    """
    path = os.path.join(worktree_root, FOLDER)
    if create:
        os.makedirs(worktree_root, exist_ok=True)
        try:
            os.mkdir(path, 0o700)
        except FileExistsError:
            pass
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        raise BudgetError(
            f'{path} does not exist. Restart the server (omni-sbx server) '
            f'so it publishes the VM budget, and check that '
            f"'sandbox.sbx.worktree_root' in its config is the same "
            f'directory as --worktree-root.'
        ) from None
    if not stat.S_ISDIR(info.st_mode):
        raise BudgetError(f'{path} is not a directory')
    if info.st_uid != os.geteuid() or info.st_mode & 0o022:
        raise BudgetError(
            f'{path} must be owned by this user and writable by no one '
            f'else (chmod 700)'
        )
    return path


def publish(worktree_root: str, budget: Budget) -> None:
    """
    Write the budget for every runner and launcher to read.

    Written to a temporary file and renamed into place, so nobody reads
    it half-written. Readable by the owner only.

    :param worktree_root: ``sbx.worktree_root``.
    :param budget: The budget.
    :raises BudgetError: If the folder is not safe.
    :raises OSError: If the file cannot be written.
    """
    where = folder(worktree_root, create=True)
    fd, staged = tempfile.mkstemp(dir=where, prefix=f'{RECORD}.')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as fh:
            fh.write(budget.model_dump_json())
        os.replace(staged, os.path.join(where, RECORD))
    except BaseException:
        if os.path.exists(staged):
            os.unlink(staged)
        raise


def read(worktree_root: str) -> Budget:
    """
    Read the budget the server published at startup.

    :param worktree_root: ``sbx.worktree_root``.
    :returns: The budget.
    :raises BudgetError: If there is none, or it cannot be read.
    """
    path = os.path.join(folder(worktree_root), RECORD)
    try:
        text = read_regular(path)
    except FileNotFoundError:
        raise BudgetError(
            f'the server has not published a VM budget to {path}. '
            f'Restart the server (omni-sbx server) so it writes one.'
        ) from None
    try:
        return Budget.model_validate_json(text)
    except ValueError as exc:
        raise BudgetError(
            f'{path} is not a VM budget this launcher can read; restart '
            f'the server so it writes a current one.'
        ) from exc


def read_regular(path: str) -> str:
    """
    Read a file, never through a link.

    Opened without following a link and checked on the open file, so
    nothing can swap it between the check and the read.

    :param path: The file.
    :returns: Its text.
    :raises FileNotFoundError: If there is none.
    :raises BudgetError: If it is a link or not a regular file, or
        cannot be read.
    """
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        raise
    except OSError as exc:
        raise BudgetError(f'cannot read {path}: {exc}') from exc
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise BudgetError(f'{path} is not a regular file')
    try:
        with os.fdopen(fd, encoding='utf-8') as fh:
            return fh.read()
    except (OSError, ValueError) as exc:
        raise BudgetError(f'cannot read {path}: {exc}') from exc
