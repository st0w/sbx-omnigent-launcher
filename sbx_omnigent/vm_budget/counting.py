"""
What every VM lease on the host holds, with what has ended left out.

The ledger counts this under the budget's lock before it admits a VM
(see :mod:`sbx_omnigent.vm_budget.ledger`). What has ended is found
only when room runs short, so most admissions never ask sbx anything.
It is removed only from this user's subfolder; another user's lease
that has ended is no longer counted, and is left for that user to
remove (see :mod:`sbx_omnigent.vm_budget.folders`).
"""

from __future__ import annotations

from collections.abc import Callable

from sbx_omnigent.vm_budget import folders, leases
from sbx_omnigent.vm_budget.folders import Filed
from sbx_omnigent.vm_budget.leases import Lease
from sbx_omnigent.vm_budget.owner import Owner


def held_beside(
    top: str,
    *,
    uid: int,
    need: int,
    budget: int,
    listed: Callable[[], frozenset[str]],
    alive: Callable[[Owner], bool],
) -> tuple[int, int] | None:
    """
    What the leases hold, when *need* does not fit beside it.

    :param top: The budget's folder, locked.
    :param uid: This user.
    :param need: Bytes wanted.
    :param budget: Bytes all VMs may hold.
    :param listed: The sandboxes sbx lists for this user.
    :param alive: Whether a process still runs.
    :returns: ``None`` when it fits, else ``(bytes held, leases)``.
    :raises BudgetError: If sbx cannot list its sandboxes, or a lease
        cannot be read.
    """
    held = folders.read_every(top, leases.read_all)
    if sum(lease.memory for lease in held.values()) + need <= budget:
        return None
    mine = listed()

    def live(filed: Filed, lease: Lease) -> bool:
        # sbx lists only this user's sandboxes.
        seen = mine if filed.uid == uid else None
        return leases.live(lease, seen, alive)

    held, ended = folders.split(held, uid, live)
    for name in ended:
        leases.remove(folders.own(top, uid), name)
    used = sum(lease.memory for lease in held.values())
    return None if used + need <= budget else (used, len(held))
