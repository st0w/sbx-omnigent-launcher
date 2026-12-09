"""
Claims: room a runner sets aside, and a VM taking it over.

A runner leaves a claim for a session's worktree before it asks the
server for the session; the server's launcher charges the session's VM
in its place (see :mod:`sbx_omnigent.vm_budget.ledger`). Each user
files its records in its own subfolder, and removes only its own (see
:mod:`sbx_omnigent.vm_budget.folders`). So when the server takes over a
claim of another user's, it cannot remove it: its VM's lease names the
claim instead (:class:`~sbx_omnigent.vm_budget.leases.Taken`), and a
claim so named is spent. A spent claim is not counted, not taken
again, and its owner removes it the next time it gives a claim back,
or when room runs short.

Only the server's naming counts: a lease filed under any other user
that names a claim is ignored, so no runner can spend another's claim
and so stop it being counted.

The sbx service runs as the server's user and makes VMs for runners of
other users. Such a runner's claim names the sandbox, and the service's
VM takes over only a claim of its caller's for that sandbox, at least
as large as the VM: so a runner cannot skip the budget, and the VM is
charged to the service's lease, which ends when the service's sbx no
longer lists it.

If the server's lease ends before the runner removes the claim, the
claim counts again until the runner gives it back: that overcharges,
never overcommits.
"""

from __future__ import annotations

import os
from collections.abc import Callable

from sbx_omnigent.vm_budget import folders, leases
from sbx_omnigent.vm_budget.folders import Filed
from sbx_omnigent.vm_budget.leases import Lease, Taken
from sbx_omnigent.vm_budget.owner import Owner


def spent(held: dict[Filed, Lease], server: int) -> frozenset[Filed]:
    """
    The claims the server's VMs took over.

    :param held: Every user's leases.
    :param server: The budget folder's owner, the server's user.
    :returns: Where each such claim is filed.
    """
    return frozenset(
        Filed(lease.took.uid, lease.took.name)
        for filed, lease in held.items()
        if filed.uid == server and lease.took is not None
    )


def pick(
    held: dict[Filed, Lease],
    *,
    worktree: str | None,
    uid: int,
    server: int,
    alive: Callable[[Owner, int], bool],
) -> Filed | None:
    """
    A claim a VM for *worktree* may take over.

    Claims for one worktree are interchangeable. Only the server takes
    over another user's: only its naming spends a claim.

    :param held: Every user's leases.
    :param worktree: The worktree the VM's session mounts.
    :param uid: The user creating the VM.
    :param server: The budget folder's owner, the server's user.
    :param alive: Whether a process still runs as a uid.
    :returns: Where the claim is filed, or ``None`` for none.
    """
    gone = spent(held, server)
    for filed, lease in sorted(held.items()):
        if (
            lease.sandbox is None
            and lease.vm is None
            and lease.worktree == worktree
            and filed not in gone
            and (filed.uid == uid or uid == server)
            and alive(lease.owner, filed.uid)
        ):
            return filed
    return None


def pick_vm(
    held: dict[Filed, Lease],
    *,
    sandbox: str,
    memory: int,
    claimant: int,
    server: int,
    alive: Callable[[Owner, int], bool],
) -> Filed | None:
    """
    A claim *claimant* set aside for the sandbox the service makes.

    :param held: Every user's leases.
    :param sandbox: The sandbox the service is about to make.
    :param memory: Bytes the VM is charged; a smaller claim is not
        taken, since the VM would then hold room nobody waited for.
    :param claimant: The user the service makes it for.
    :param server: The budget folder's owner, the server's user.
    :param alive: Whether a process still runs as a uid.
    :returns: Where the claim is filed, or ``None`` for none.
    """
    gone = spent(held, server)
    for filed, lease in sorted(held.items()):
        if (
            lease.sandbox is None
            and lease.vm == sandbox
            and filed.uid == claimant
            and lease.memory >= memory
            and filed not in gone
            and alive(lease.owner, filed.uid)
        ):
            return filed
    return None


def take_vm(
    top: str,
    name: str,
    lease: Lease,
    *,
    claimant: int,
    uid: int,
    alive: Callable[[Owner, int], bool],
) -> Lease | None:
    """
    Turn *claimant*'s claim for *lease*'s sandbox into *lease*.

    :param top: The budget's folder, locked.
    :param name: The VM lease's file name.
    :param lease: The VM's lease; it names its sandbox.
    :param claimant: The user the VM is made for.
    :param uid: The user making it: the service's, the server's.
    :param alive: Whether a process still runs as a uid.
    :returns: The lease written, or ``None`` when there was no claim
        to take.
    :raises BudgetError: If a lease cannot be read.
    """
    if lease.sandbox is None:
        return None
    held = folders.read_every(top, leases.read_all)
    found = pick_vm(
        held, sandbox=lease.sandbox, memory=lease.memory,
        claimant=claimant, server=os.lstat(top).st_uid, alive=alive,
    )
    if found is None:
        return None
    return _take_over(top, found, name, lease, uid)


def take(
    top: str,
    name: str,
    lease: Lease,
    *,
    uid: int,
    alive: Callable[[Owner, int], bool],
) -> Lease | None:
    """
    Turn a live claim for *lease*'s worktree into *lease*.

    Its lease is returned so the VM's later rewrites (marking it
    created) keep naming the claim: a rewrite without it would let
    the claim count again.

    :param top: The budget's folder, locked.
    :param name: The VM lease's file name.
    :param lease: The VM's lease.
    :param uid: The user creating the VM.
    :param alive: Whether a process still runs as a uid.
    :returns: The lease written, or ``None`` when no claim was taken.
    :raises BudgetError: If a lease cannot be read.
    """
    held = folders.read_every(top, leases.read_all)
    found = pick(
        held, worktree=lease.worktree, uid=uid,
        server=os.lstat(top).st_uid, alive=alive,
    )
    if found is None:
        return None
    return _take_over(top, found, name, lease, uid)


def _take_over(
    top: str, found: Filed, name: str, lease: Lease, uid: int
) -> Lease:
    """
    Write *lease* in place of the claim at *found*.

    This user's own claim is removed; another user's is named in the
    lease, which spends it.

    :param top: The budget's folder, locked.
    :param found: The claim.
    :param name: The VM lease's file name.
    :param lease: The VM's lease.
    :param uid: The user making the VM.
    :returns: The lease written.
    """
    mine = folders.own(top, uid)
    if found.uid == uid:
        leases.write(mine, name, lease)
        leases.remove(mine, found.name)
        return lease
    took = Taken(uid=found.uid, name=found.name)
    written = lease.model_copy(update={'took': took})
    leases.write(mine, name, written)
    return written


def give_back(top: str, *, uid: int, worktree: str, me: Owner) -> bool:
    """
    Remove one claim of this process for *worktree* that no VM took.

    This user's spent claims go too.

    :param top: The budget's folder, locked.
    :param uid: This user.
    :param worktree: The worktree it was for.
    :param me: This process.
    :returns: Whether one no VM took was given back.
    :raises BudgetError: If a lease cannot be read.
    """
    held = folders.read_every(top, leases.read_all)
    gone = spent(held, os.lstat(top).st_uid)
    mine = folders.own(top, uid)
    given = False
    for filed, lease in sorted(held.items()):
        if filed.uid != uid or lease.sandbox is not None:
            continue
        if filed in gone:
            leases.remove(mine, filed.name)
        elif not given and lease.worktree == worktree and lease.owner == me:
            leases.remove(mine, filed.name)
            given = True
    return given
