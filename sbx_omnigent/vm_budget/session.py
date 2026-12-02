"""
Admitting an agent session's VM, as the server's launcher creates it.

The launcher fails in its own words (``click.ClickException``), and a
VM the budget has no room for is one more such failure.
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterator

import click

from sbx_omnigent.vm_budget.ledger import Ledger
from sbx_omnigent.vm_budget.record import BudgetError

#: Longest a session nobody claimed for waits for room. Well inside
#: Omnigent's 240 s wait for a launch, so a launch that cannot start
#: fails as itself rather than as a lost message (see
#: :mod:`sbx_omnigent.vm_budget.ledger`).
SESSION_WAIT_S = 60.0


@contextlib.contextmanager
def session_admission(
    ledger: Ledger | None, sandbox: str, worktree: str | None
) -> Iterator[None]:
    """
    Hold an agent session's VM lease while it is created.

    :param ledger: The host's VM budget, or ``None`` for none.
    :param sandbox: The sandbox name.
    :param worktree: The run worktree it mounts, whose claim it takes
        over; ``None`` for a session no runner claimed for.
    :raises click.ClickException: If the budget has no room, or cannot
        be read.
    """
    if ledger is None:
        yield
        return
    with contextlib.ExitStack() as stack:
        try:
            stack.enter_context(
                ledger.admitted(
                    sandbox, worktree=worktree, wait_s=SESSION_WAIT_S
                )
            )
        except BudgetError as exc:
            raise click.ClickException(str(exc)) from exc
        yield
