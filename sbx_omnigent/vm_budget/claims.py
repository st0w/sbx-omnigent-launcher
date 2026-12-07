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
            and lease.worktree == worktree
            and filed not in gone
            and (filed.uid == uid or uid == server)
            and alive(lease.owner, filed.uid)
        ):
            return filed
    return None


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
