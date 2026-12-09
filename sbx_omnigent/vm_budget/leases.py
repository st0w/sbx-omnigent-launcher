"""
The leases in the budget's folder: one per VM, held or on its way.

A lease charges one VM's memory against the budget. It is one of:

- a **claim**: room a runner set aside for an agent session it is about
  to ask the server for. It names the worktree the session mounts, not
  a sandbox, since the server names the sandbox. Claims for one
  worktree are interchangeable: a review stage's reviewers all mount
  the same worktree read-only, and any of their VMs may take any of
  their claims. A runner that reaches sbx through the sbx service also
  claims room for each VM the service makes for it (an image build,
  the gate, the egress check): that claim names the sandbox, and only
  the service's lease for that sandbox, no larger, takes it over.
- a **VM** being created: a sandbox name whose ``sbx create`` has not
  returned yet.
- a **VM** created.

What has ended is found, not reported: a claim ends with its process,
a created VM ends when sbx no longer lists it, and one being created
ends when neither holds. sbx lists only the calling user's sandboxes,
so a created VM of another user's is counted until that user finds it
ended. No process has to clean up after itself, so a
crash frees what the crashed process held.
"""

from __future__ import annotations

import os
import re
import secrets
import tempfile
from collections.abc import Callable
from typing import Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
)

from sbx_omnigent.vm_budget.owner import Owner
from sbx_omnigent.vm_budget.record import BudgetError, read_regular

#: A lease's file name: its kind and a name safe in a path.
_FILE = re.compile(r'(claim|vm)-([A-Za-z0-9][A-Za-z0-9_.-]{0,127})\.json')

#: A lease's mode: the group reads it.
_MODE = 0o640

#: A sandbox name a lease can carry in its file name.
_SANDBOX = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}')


class Taken(BaseModel):
    """
    A claim of another user's that a VM was charged in place of.

    The server cannot remove a claim from a runner's subfolder, so its
    VM's lease names the claim instead, and the claim counts as spent
    (see :mod:`sbx_omnigent.vm_budget.claims`).

    :param uid: The user whose subfolder holds the claim.
    :param name: The claim's file name.
    """

    model_config = ConfigDict(frozen=True, extra='forbid')

    uid: StrictInt = Field(ge=0)
    name: StrictStr = Field(pattern=r'^claim-[0-9a-f]{16}\.json$')


class Lease(BaseModel):
    """
    One VM's charge against the budget.

    :param version: The lease's format; bumped when its shape changes.
    :param memory: Bytes charged.
    :param owner: The process that took it.
    :param sandbox: The VM's sandbox name; ``None`` for a claim.
    :param worktree: The worktree its session mounts, when known.
    :param created: Whether ``sbx create`` returned for its sandbox.
    :param took: The claim of another user's this VM took over, if
        any.
    :param vm: For a claim, the sandbox the sbx service makes with it;
        ``None`` for a session's claim.
    """

    model_config = ConfigDict(frozen=True, extra='forbid')

    version: Literal[1] = 1
    memory: StrictInt = Field(gt=0)
    owner: Owner
    sandbox: StrictStr | None = None
    worktree: StrictStr | None = None
    created: StrictBool = False
    took: Taken | None = None
    vm: StrictStr | None = None


def live(
    lease: Lease,
    listed: frozenset[str] | None,
    alive: Callable[[Owner], bool],
) -> bool:
    """
    Whether a lease still holds memory.

    :param lease: The lease.
    :param listed: The sandboxes sbx lists for the lease's user, or
        ``None`` when they cannot be listed: sbx lists only the
        calling user's sandboxes, so a VM of another user's is
        counted for as long as it may be up.
    :param alive: Whether a process still runs.
    :returns: Whether it must still be charged.
    """
    if lease.sandbox is None:
        return alive(lease.owner)
    if listed is None:
        return lease.created or alive(lease.owner)
    if lease.sandbox in listed:
        return True
    return not lease.created and alive(lease.owner)


def vm_file(sandbox: str) -> str:
    """
    The file name of a VM's lease.

    :param sandbox: The sandbox name.
    :returns: Its lease's file name.
    :raises BudgetError: If the name cannot be a file name.
    """
    if not _SANDBOX.fullmatch(sandbox):
        raise BudgetError(f'sandbox name {sandbox!r} cannot be leased')
    return f'vm-{sandbox}.json'


def claim_file() -> str:
    """:returns: A new claim's file name, unique to it."""
    return f'claim-{secrets.token_hex(8)}.json'


def read_all(folder: str, uid: int | None = None) -> dict[str, Lease]:
    """
    Every lease in one user's subfolder.

    :param folder: The subfolder.
    :param uid: The user who must own every lease in it, or ``None``
        for anyone.
    :returns: Each lease by its file name.
    :raises BudgetError: If a lease cannot be read. It is never
        skipped: a lease left out would let a VM start the host has
        no room for.
    """
    with os.scandir(folder) as entries:
        names = [e.name for e in entries if _FILE.fullmatch(e.name)]
    leases: dict[str, Lease] = {}
    for name in names:
        path = os.path.join(folder, name)
        try:
            text = read_regular(path, uid=uid)
            leases[name] = Lease.model_validate_json(text)
        except FileNotFoundError:
            continue  # ended between the listing and the read
        except ValueError as exc:
            raise BudgetError(
                f'{path} is not a lease this launcher can read. Remove '
                f'it once no VM it names is running.'
            ) from exc
    return leases


def write(folder: str, name: str, lease: BaseModel) -> None:
    """
    Write a lease, replacing any of that name.

    A run's disk reservation is written the same way (see
    :mod:`sbx_omnigent.vm_budget.disk`). Readable by the folder's
    group, so every runner user counts it.

    :param folder: This user's subfolder.
    :param name: Its file name.
    :param lease: The lease, or a disk reservation.
    :raises OSError: If it cannot be written.
    """
    fd, staged = tempfile.mkstemp(dir=folder, prefix='.staged-')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as fh:
            os.fchmod(fh.fileno(), _MODE)
            fh.write(lease.model_dump_json())
        os.replace(staged, os.path.join(folder, name))
    except BaseException:
        if os.path.exists(staged):
            os.unlink(staged)
        raise


def remove(folder: str, name: str) -> None:
    """
    Remove a lease, if it is still there.

    :param folder: This user's subfolder: a user removes only its own.
    :param name: Its file name.
    """
    try:
        os.unlink(os.path.join(folder, name))
    except FileNotFoundError:
        pass
