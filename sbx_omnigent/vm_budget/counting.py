"""
What every VM lease on the host holds, with what has ended left out.

The ledger counts this under the budget's lock before it admits a VM
(see :mod:`sbx_omnigent.vm_budget.ledger`). What has ended is found
only when room runs short, so most admissions never ask sbx anything.
It is removed only from this user's subfolder; another user's lease
that has ended is no longer counted, and is left for that user to
remove (see :mod:`sbx_omnigent.vm_budget.folders`). A claim the
server's VM took over counts as ended: the VM's lease charges it (see
:mod:`sbx_omnigent.vm_budget.claims`).
"""

from __future__ import annotations

import os
from collections.abc import Callable

from sbx_omnigent.vm_budget import claims, folders, leases
from sbx_omnigent.vm_budget.folders import Filed
from sbx_omnigent.vm_budget.leases import Lease
from sbx_omnigent.vm_budget.listing import Listing
from sbx_omnigent.vm_budget.owner import Owner


def held_beside(
    top: str,
    *,
    uid: int,
    need: int,
    budget: int,
    listed: Callable[[], Listing],
    alive: Callable[[Owner, int], bool],
) -> tuple[int, int] | None:
    """
    What the leases hold, when *need* does not fit beside it.

    :param top: The budget's folder, locked.
    :param uid: This user.
    :param need: Bytes wanted.
    :param budget: Bytes all VMs may hold.
    :param listed: The sandboxes one user's sbx lists.
    :param alive: Whether a process still runs as a uid.
    :returns: ``None`` when it fits, else ``(bytes held, leases)``.
    :raises BudgetError: If sbx cannot list its sandboxes, or a lease
        cannot be read.
    """
    held = folders.read_every(top, leases.read_all)
    if sum(lease.memory for lease in held.values()) + need <= budget:
        return None
    shown = listed()
    gone = claims.spent(held, os.lstat(top).st_uid)

    def live(filed: Filed, lease: Lease) -> bool:
        if filed in gone:
            return False  # its VM's lease charges it
        # A listing tells only of its own user's sandboxes.
        seen = shown.names if filed.uid == shown.uid else None
        return leases.live(lease, seen, lambda who: alive(who, filed.uid))

    held, ended = folders.split(held, uid, live)
    for name in ended:
        leases.remove(folders.own(top, uid), name)
    used = sum(lease.memory for lease in held.values())
    return None if used + need <= budget else (used, len(held))
