"""
Whose records go where in the budget's folder: one subfolder per user.

The server and every runner write leases and disk reservations to the
budget's folder (see :mod:`sbx_omnigent.vm_budget.record`). When they
all ran as one OS user, any of them could remove any record. A runner
per project runs as its own user, and one project's runner must not be
able to remove another's records, nor the server's.

So each user files its records in its own subfolder, named by its uid
and owned by it::

    <worktree_root>/.sbx-omnigent-vms/      the server's user, 0750
        budget.json, lock                    the server's user, 0640
        <uid>/                               that uid, 0750
            claim-*.json, vm-*.json, disk-*.json   that uid, 0640

Everyone with read access to the folder (its group) reads every
subfolder, so every VM and every run is counted. A process writes and
removes only in its own. A record of another user that has ended is
left for that user to remove; it is no longer counted.

A subfolder, or a record in it, that is not owned by the uid it is
filed under is refused, never skipped: a record left out would let a
VM start the host has no room for.

The server's user makes its own subfolder. Any other user's is made
for it by the host's setup, since only the folder's owner can create
anything in the folder.
"""

from __future__ import annotations

import os
import re
import stat
from collections.abc import Callable
from typing import NamedTuple

from sbx_omnigent.vm_budget.record import BudgetError, make_dir

#: A subfolder's name: a uid.
_UID = re.compile(r'(0|[1-9][0-9]{0,9})')

#: Records of the layout before subfolders, at the top of the folder.
_FLAT = re.compile(
    r'((claim|vm|disk)-[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\.json'
    r'|\.staged-.+)'
)

#: The mode a subfolder is made with: the group reads it.
_MODE = 0o750


class Filed(NamedTuple):
    """
    Where one record is filed.

    :param uid: The user whose subfolder holds it.
    :param name: Its file name.
    """

    uid: int
    name: str


def own(top: str, uid: int) -> str:
    """
    The subfolder this user files its records in.

    Made when this user owns the folder; any other user's is made by
    the host's setup.

    :param top: The budget's folder, checked.
    :param uid: This user.
    :returns: Its path.
    :raises BudgetError: If it is missing and this user cannot make it,
        or it is not safe.
    """
    path = os.path.join(top, str(uid))
    if uid == os.lstat(top).st_uid:
        make_dir(path, _MODE)
    if not os.path.lexists(path):
        raise BudgetError(
            f'{path} does not exist. Only the owner of {top} can make '
            f'it: the host setup makes one per runner user, owned by '
            f"uid {uid}, mode 2750, in the folder's group."
        )
    _check(path, uid)
    return path


def read_every[T](
    top: str, read: Callable[[str, int], dict[str, T]]
) -> dict[Filed, T]:
    """
    Every user's records of one kind.

    :param top: The budget's folder, checked.
    :param read: Reads one subfolder's records of that kind, given the
        subfolder and the uid every record in it must be owned by.
    :returns: Each record by where it is filed.
    :raises BudgetError: If a subfolder is not safe, or cannot be read.
    """
    every: dict[Filed, T] = {}
    for uid, path in _each(top):
        try:
            found = read(path, uid)
        except PermissionError as exc:
            raise BudgetError(_unreadable(path, exc)) from exc
        for name, held in found.items():
            every[Filed(uid, name)] = held
    return every


def split[T](
    held: dict[Filed, T], uid: int, live: Callable[[Filed, T], bool]
) -> tuple[dict[Filed, T], list[str]]:
    """
    Sort records into those still live and this user's that ended.

    A record of another user that has ended is in neither: it is no
    longer counted, and only that user can remove it.

    :param held: Every user's records.
    :param uid: This user.
    :param live: Whether a record still holds what it charges.
    :returns: The live records, and the file names of this user's
        ended ones, to remove from its own subfolder.
    """
    kept: dict[Filed, T] = {}
    ended: list[str] = []
    for filed, record in held.items():
        if live(filed, record):
            kept[filed] = record
        elif filed.uid == uid:
            ended.append(filed.name)
    return kept, ended


def remove_flat(top: str) -> list[str]:
    """
    Remove records of the layout before subfolders.

    Only the server calls this, as it starts: a restart ends every VM,
    so no such record is still live, and no runner of a launcher that
    files them may run beside this one.

    :param top: The budget's folder, checked, owned by this user.
    :returns: The names removed.
    """
    removed: list[str] = []
    with os.scandir(top) as entries:
        names = [e.name for e in entries if _FLAT.fullmatch(e.name)]
    for name in names:
        try:
            os.unlink(os.path.join(top, name))
        except FileNotFoundError:
            continue
        removed.append(name)
    return removed


def _each(top: str) -> list[tuple[int, str]]:
    """
    Every user's subfolder, checked.

    :param top: The budget's folder, checked.
    :returns: Each uid with its subfolder's path.
    :raises BudgetError: If one is not safe, or the folder cannot be
        read.
    """
    try:
        with os.scandir(top) as entries:
            names = [e.name for e in entries if _UID.fullmatch(e.name)]
    except PermissionError as exc:
        raise BudgetError(_unreadable(top, exc)) from exc
    found: list[tuple[int, str]] = []
    for name in sorted(names):
        path = os.path.join(top, name)
        _check(path, int(name))
        found.append((int(name), path))
    return found


def _check(path: str, uid: int) -> None:
    """
    Refuse a subfolder that does not belong to the uid it is named for.

    :param path: The subfolder.
    :param uid: The uid it is named for.
    :raises BudgetError: If it is a link or not a directory, is owned
        by another user, or others can write it.
    """
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        raise BudgetError(f'{path} does not exist') from None
    if not stat.S_ISDIR(info.st_mode):
        raise BudgetError(f'{path} is not a directory')
    if info.st_uid != uid:
        raise BudgetError(
            f'{path} holds the records of uid {uid}, but uid '
            f'{info.st_uid} owns it. Remove it once no VM or run of '
            f'either is running.'
        )
    if info.st_mode & 0o022:
        raise BudgetError(
            f'{path} must be writable by its owner only '
            f'(chmod {_MODE:o})'
        )


def _unreadable(path: str, exc: OSError) -> str:
    """
    Why a folder could not be read, and what to change.

    :param path: The folder.
    :param exc: The failure.
    :returns: The refusal's text.
    """
    return (
        f'cannot read {path}: {exc.strerror}. Every runner user must be '
        f"in the budget folder's group, which must be able to read it "
        f'and every subfolder.'
    )
