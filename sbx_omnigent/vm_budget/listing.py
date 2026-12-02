"""
Which sandboxes sbx lists, so leases whose VM is gone can be pruned.

Only names are read (``sbx ls -q``), and only to test membership.
"""

from __future__ import annotations

from sbx_omnigent import sbx_cli
from sbx_omnigent.vm_budget.record import BudgetError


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
