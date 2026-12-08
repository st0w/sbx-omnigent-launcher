"""
Which sandboxes sbx lists, so leases whose VM is gone can be pruned.

Only names are read (``sbx ls -q``), and only to test membership. sbx
lists only the sandboxes of the user who runs it, so a listing carries
that user's uid: it can only end leases filed under that uid. A runner
that does not run sbx itself gets its listing from the sbx service,
which names the server's user by the socket's peer credentials (see
:mod:`sbx_omnigent.sbx_access.client`).
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from sbx_omnigent import sbx_cli
from sbx_omnigent.vm_budget.record import BudgetError


@dataclass(frozen=True)
class Listing:
    """
    The sandboxes one user's sbx lists.

    :param uid: The user whose sandboxes these are.
    :param names: Their names.
    """

    uid: int
    names: frozenset[str]


def local_listing(runner: sbx_cli.Runner | None = None) -> Listing:
    """
    The sandboxes this process's sbx lists.

    :param runner: Subprocess runner; ``None`` means ``subprocess.run``.
    :returns: Them, named as this user's.
    :raises BudgetError: If sbx cannot list them.
    """
    return Listing(os.geteuid(), listed_sandboxes(runner))


def listed_sandboxes(runner: sbx_cli.Runner | None = None) -> frozenset[str]:
    """
    The sandboxes sbx lists for this user.

    :param runner: Subprocess runner; ``None`` means ``subprocess.run``.
    :returns: Their names.
    :raises BudgetError: If sbx cannot list them. What has ended cannot
        be told apart from what runs, so nothing is pruned.
    """
    try:
        proc = sbx_cli.run(
            ['sbx', 'ls', '-q'],
            timeout_s=sbx_cli.PROBE_TIMEOUT_S,
            runner=runner,
        )
    except (OSError, sbx_cli.SbxNotResponding) as exc:
        raise BudgetError(f'cannot list sandboxes: {exc}') from exc
    if proc.returncode != 0:
        raise BudgetError(
            f'`sbx ls -q` failed (rc={proc.returncode}): '
            f'{(proc.stderr or "").strip()}'
        )
    return frozenset(
        line.strip() for line in proc.stdout.splitlines() if line.strip()
    )
