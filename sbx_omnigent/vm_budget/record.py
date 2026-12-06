"""
The budget the server publishes, and the folder it lives in.

Only the server reads the sandbox config (``sandbox.sbx.memory`` and
``sandbox.sbx.vm_memory_reserve``), once at startup. It works out the
budget and writes it to :data:`RECORD` in :data:`FOLDER`, at the top of
``sbx.worktree_root``, which every runner's ``--worktree-root`` already
equals (see :mod:`sbx_omnigent.egress`). The folder also holds every
VM's lease (see :mod:`sbx_omnigent.vm_budget.ledger`) and every run's
disk reservation (see :mod:`sbx_omnigent.vm_budget.disk`), each in its
writer's own subfolder (see :mod:`sbx_omnigent.vm_budget.folders`). It
is never mounted into a VM: only directories under ``nodes/`` of a run
are.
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

#: The folder's mode: every runner user reads it through its group.
_FOLDER_MODE = 0o750

#: The budget's mode: the group reads it.
_RECORD_MODE = 0o640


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


def folder(
    worktree_root: str, *, create: bool = False, uid: int | None = None
) -> str:
    """
    The budget's folder, checked safe to trust.

    It must be a real directory, not a link, writable by no one but
    its owner: what it holds decides how many VMs start. Its owner is
    the server's user. A runner of the same user trusts it as its own.
    A runner of another user trusts it only when the worktree root's
    owner owns it too, and nobody else can write the worktree root:
    otherwise anyone who could write there might have made the folder
    in the server's place.

    :param worktree_root: ``sbx.worktree_root``.
    :param create: Make it when it does not exist, readable by its
        group (the server, as it publishes).
    :param uid: The user reading it; ``None`` for this process's.
    :returns: Its path.
    :raises BudgetError: If it is missing (and not created), or not
        safe.
    """
    me = os.geteuid() if uid is None else uid
    path = os.path.join(worktree_root, FOLDER)
    if create:
        os.makedirs(worktree_root, exist_ok=True)
        make_dir(path, _FOLDER_MODE)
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
    if info.st_mode & 0o022:
        raise BudgetError(
            f'{path} must be writable by its owner only '
            f'(chmod {_FOLDER_MODE:o})'
        )
    if info.st_uid != me:
        _trust_server(worktree_root, path, info.st_uid)
    return path


def make_dir(path: str, mode: int) -> None:
    """
    Make a folder with exactly *mode*, if it does not exist.

    The mode is set after the folder is made, so the process's umask
    cannot take the group's read access away. A setgid bit inherited
    from the parent is kept: files made in the folder then carry the
    group every runner user reads them through.

    :param path: The folder.
    :param mode: Its permission bits.
    :raises OSError: If it cannot be made.
    """
    try:
        os.mkdir(path, mode)
    except FileExistsError:
        return
    inherited = os.lstat(path).st_mode & stat.S_ISGID
    os.chmod(path, mode | inherited)


def _trust_server(worktree_root: str, path: str, owner: int) -> None:
    """
    Trust a folder another user made, if that user owns the root too.

    :param worktree_root: ``sbx.worktree_root``.
    :param path: The budget's folder.
    :param owner: Its owner.
    :raises BudgetError: If the root is owned by someone else, or
        others can write it.
    """
    root = os.lstat(worktree_root)
    if (
        not stat.S_ISDIR(root.st_mode)
        or root.st_uid != owner
        or root.st_mode & 0o022
    ):
        raise BudgetError(
            f'{path} is owned by uid {owner}, so it is trusted only '
            f'when {worktree_root} is a directory that uid owns, '
            f'writable by no one else (chmod 755 or 750).'
        )


def publish(worktree_root: str, budget: Budget) -> None:
    """
    Write the budget for every runner and launcher to read.

    Written to a temporary file and renamed into place, so nobody reads
    it half-written. Readable by the folder's group, which every
    runner user is in.

    :param worktree_root: ``sbx.worktree_root``.
    :param budget: The budget.
    :raises BudgetError: If the folder is not safe.
    :raises OSError: If the file cannot be written.
    """
    where = folder(worktree_root, create=True)
    fd, staged = tempfile.mkstemp(dir=where, prefix=f'{RECORD}.')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as fh:
            os.fchmod(fh.fileno(), _RECORD_MODE)
            fh.write(budget.model_dump_json())
        os.replace(staged, os.path.join(where, RECORD))
    except BaseException:
        if os.path.exists(staged):
            os.unlink(staged)
        raise


def read(worktree_root: str, *, uid: int | None = None) -> Budget:
    """
    Read the budget the server published at startup.

    :param worktree_root: ``sbx.worktree_root``.
    :param uid: The user reading it; ``None`` for this process's.
    :returns: The budget.
    :raises BudgetError: If there is none, it cannot be read, or the
        folder's owner did not write it.
    """
    where = folder(worktree_root, uid=uid)
    path = os.path.join(where, RECORD)
    try:
        text = read_regular(path, uid=os.lstat(where).st_uid)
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


def read_regular(path: str, *, uid: int | None = None) -> str:
    """
    Read a file, never through a link.

    Opened without following a link and checked on the open file, so
    nothing can swap it between the check and the read.

    :param path: The file.
    :param uid: The user who must own it, or ``None`` for anyone. A
        user can link another user's file into its own folder; this
        keeps that file from passing for one of its own.
    :returns: Its text.
    :raises FileNotFoundError: If there is none.
    :raises BudgetError: If it is a link, not a regular file, owned by
        a user other than *uid*, or cannot be read.
    """
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        raise
    except OSError as exc:
        raise BudgetError(f'cannot read {path}: {exc}') from exc
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode):
        os.close(fd)
        raise BudgetError(f'{path} is not a regular file')
    if uid is not None and info.st_uid != uid:
        os.close(fd)
        raise BudgetError(
            f'{path} must be owned by uid {uid}, not uid {info.st_uid}'
        )
    try:
        with os.fdopen(fd, encoding='utf-8') as fh:
            return fh.read()
    except (OSError, ValueError) as exc:
        raise BudgetError(f'cannot read {path}: {exc}') from exc
