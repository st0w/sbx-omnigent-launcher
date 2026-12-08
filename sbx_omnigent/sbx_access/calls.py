"""What the sbx service does for each request."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

import click

from sbx_omnigent import sbx_cli
from sbx_omnigent.sbx_access.protocol import ListSandboxes, Probe, Reply
from sbx_omnigent.vm_budget.listing import listed_sandboxes
from sbx_omnigent.vm_budget.record import BudgetError


@dataclass(frozen=True)
class Sbx:
    """
    The sbx work the service does, as the server's user.

    :param probe: Refuses unless sbx answers.
    :param listed: The sandboxes sbx lists.
    """

    probe: Callable[[], None] = sbx_cli.require_responsive
    listed: Callable[[], frozenset[str]] = listed_sandboxes


def answer(request: Probe | ListSandboxes, sbx: Sbx) -> Reply:
    """
    Do what a request asks.

    :param request: The request.
    :param sbx: The sbx work.
    :returns: The reply, carrying sbx's refusal when it failed.
    """
    if isinstance(request, Probe):
        try:
            sbx.probe()
        except click.ClickException as exc:
            return Reply(ok=False, error=exc.format_message())
        return Reply(ok=True)
    try:
        names = sbx.listed()
    except BudgetError as exc:
        return Reply(ok=False, error=str(exc))
    return Reply(ok=True, sandboxes=tuple(sorted(names)))
