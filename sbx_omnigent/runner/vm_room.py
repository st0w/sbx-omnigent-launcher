"""
Room on the host's VM budget for each VM a run stands up.

Before the runner asks the server for an agent session, it waits for
room and leaves a claim for the session's worktree. The server's
launcher takes that claim over as it creates the VM, with no wait of
its own (see :mod:`sbx_omnigent.vm_budget.ledger`). A claim no VM took,
because asking failed, is given back, and so is one left behind when a
session is disposed. Any claim still held ends with the runner.

VMs the runner creates and removes itself (the verify gate, the egress
check, an image build) hold a lease for as long as they are up.

A runner built outside the command has no budget, and all of this does
nothing.
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterator

import click

from sbx_omnigent.runner.errors import PipelineRunError
from sbx_omnigent.vm_budget.ledger import Ledger
from sbx_omnigent.vm_budget.record import BudgetError


@contextlib.contextmanager
def claimed(
    ledger: Ledger | None, worktree: str, label: str
) -> Iterator[None]:
    """
    Set room aside for a session while the server is asked for it.

    Waits as long as it takes. When the block fails, the claim is
    given back: no VM will take it.

    :param ledger: The host's VM budget, or ``None`` for none.
    :param worktree: The worktree the session mounts.
    :param label: The node it serves, for messages.
    :raises PipelineRunError: If the budget cannot be read, or one
        session VM is more than all of it.
    """
    if ledger is None:
        yield
        return
    try:
        ledger.claim(worktree)
    except BudgetError as exc:
        raise PipelineRunError(
            f'{label}: no room can be set aside for its VM: {exc}'
        ) from exc
    try:
        yield
    except BaseException:
        give_back(ledger, worktree)
        raise


def give_back(ledger: Ledger | None, worktree: str | None) -> None:
    """
    Give back a claim of this run that no VM took, if one is left.

    Never raises: a claim left behind only overcharges the budget, and
    ends with the runner.

    :param ledger: The host's VM budget, or ``None`` for none.
    :param worktree: The worktree it was for, or ``None`` when not
        known.
    """
    if ledger is None or worktree is None:
        return
    try:
        ledger.release_claim(worktree)
    except (BudgetError, OSError) as exc:
        click.echo(
            f'[budget] could not give back the room set aside for a VM '
            f'on {worktree}; it is freed when this run ends: {exc}'
        )


def held(
    ledger: Ledger | None, sandbox: str, memory: str | None
) -> contextlib.AbstractContextManager[None]:
    """
    Hold room for a VM the runner creates and removes itself.

    :param ledger: The host's VM budget, or ``None`` for none.
    :param sandbox: Its sandbox name.
    :param memory: Its ``--memory`` value, or ``None`` for sbx's
        default.
    :returns: A context to create and remove the VM in. It raises
        :class:`~sbx_omnigent.vm_budget.record.BudgetError` on entry
        when the VM can never fit or the budget cannot be read.
    """
    if ledger is None:
        return contextlib.nullcontext()
    return ledger.held(sandbox, memory=memory)
