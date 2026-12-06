"""
Publishing the VM budget when the server starts.

The server works the budget out from its sandbox config and publishes
it for every runner, then hands its launchers the ledger they admit
each session's VM against (see :mod:`sbx_omnigent.vm_budget.session`).

It also makes what only the folder's owner can make: the lock file,
which runners of other users open read-only, and its own subfolder
(see :mod:`sbx_omnigent.vm_budget.folders`). And it removes records
left from before subfolders: a restart ended every VM they could name.
"""

from __future__ import annotations

import os

from sbx_omnigent.vm_budget import folders, lock, record, sizes
from sbx_omnigent.vm_budget.ledger import Ledger
from sbx_omnigent.vm_budget.record import BudgetError


def start(
    worktree_root: str | None, reserve: object, memory: str | None
) -> Ledger | None:
    """
    Publish the budget for the server's sandbox config.

    :param worktree_root: ``sandbox.sbx.worktree_root``, or ``None``
        when the server runs no pipelines; then there is no budget.
    :param reserve: ``sandbox.sbx.vm_memory_reserve`` as configured.
    :param memory: ``sandbox.sbx.memory``.
    :returns: The ledger every session VM is admitted against, or
        ``None``.
    :raises ValueError: If the reserve is not a size, the budget cannot
        hold one session VM, or it cannot be published. The server
        must not start with no budget for its launchers to admit
        VMs against.
    """
    if worktree_root is None:
        return None
    if reserve is not None and not isinstance(reserve, str):
        raise ValueError(
            "server config 'sandbox.sbx.vm_memory_reserve' must be a "
            "string, e.g. '8g'"
        )
    try:
        budget = record.for_server(
            host=sizes.host_memory(), reserve=reserve, memory=memory
        )
        record.publish(worktree_root, budget)
        with lock.locked(worktree_root) as top:
            folders.own(top, os.geteuid())
            folders.remove_flat(top)
    except (BudgetError, OSError, ValueError) as exc:
        raise ValueError(f'cannot publish the VM budget: {exc}') from exc
    return Ledger(worktree_root)
