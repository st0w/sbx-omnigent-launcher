"""
A runner's reads of sbx's host, made by the sbx service.

Free space and the VM images sbx holds are read where sbx keeps them,
under the home of the user the service runs as, not the runner's own.
agy's token harvester is the service user's too: the runner reads its
state and never starts one.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Literal

import click

from sbx_omnigent import orphans, sbx_cli
from sbx_omnigent.sbx_access.host_protocol import AgyState, AskHost, DiskState
from sbx_omnigent.sbx_access.protocol import AnyRequest, Reply
from sbx_omnigent.sbx_access.recipes import MARGIN_S
from sbx_omnigent.vm_budget.listing import Listing
from sbx_omnigent.vm_budget.record import BudgetError

#: Sends one request with a time budget: the reply, and who answered.
Call = Callable[[AnyRequest, float], tuple[Reply, int]]

#: What one question may take: reading the store, or the harvest lock.
ASK_BUDGET_S = sbx_cli.PROBE_TIMEOUT_S + MARGIN_S


class HostUnknown(click.ClickException):
    """The sbx service could not say a fact about its host."""


class ServiceHost:
    """
    The facts, asked of the sbx service.

    :param call: Sends a request to the service.
    :param listing: The sandboxes the service's sbx lists.
    """

    def __init__(self, call: Call, listing: Callable[[], Listing]) -> None:
        self._call = call
        self._listing = listing

    def free_bytes(self) -> int:
        """
        :returns: Bytes free where the service's sbx keeps VM images.
        :raises BudgetError: If the service cannot say.
        """
        try:
            return self._disk().free
        except HostUnknown as exc:
            raise BudgetError(exc.format_message()) from exc

    def store_layers(self) -> tuple[int, int]:
        """
        :returns: The VM images the service's sbx holds, and their
            bytes; ``(0, 0)`` when the service cannot say.
        """
        try:
            disk = self._disk()
        except HostUnknown:
            return 0, 0
        return disk.layers, disk.layer_bytes

    def leaked(self) -> str | None:
        """
        :returns: A sentence naming leaked VM images, or ``None``,
            also when the service cannot say.
        """
        try:
            disk = self._disk()
            live = len(self._listing().names)
        except (HostUnknown, BudgetError):
            return None
        return orphans.leak_advice(disk.layers, disk.layer_bytes, live)

    def harvest_age_s(self) -> float | None:
        """
        :returns: Seconds since the service user's harvester last
            refreshed agy's token; ``None`` when it never did, or the
            service cannot say, which reads as stale.
        """
        try:
            return self._agy().age_s
        except HostUnknown:
            return None

    def harvester_running(self) -> bool:
        """
        :returns: Whether the service user runs agy's harvester.
        :raises HostUnknown: If the service cannot say.
        """
        return self._agy().running

    def _disk(self) -> DiskState:
        """
        :returns: The disk the service's sbx uses.
        :raises HostUnknown: If the service cannot say.
        """
        disk = self._ask('disk').disk
        if disk is None:
            raise HostUnknown('the sbx service did not measure its disk')
        return disk

    def _agy(self) -> AgyState:
        """
        :returns: The service user's agy harvester.
        :raises HostUnknown: If the service cannot say.
        """
        state = self._ask('agy').agy
        if state is None:
            raise HostUnknown('the sbx service did not say how agy is')
        return state

    def _ask(self, what: Literal['disk', 'agy']) -> Reply:
        """
        Ask the service one fact.

        :param what: The fact.
        :returns: Its reply.
        :raises HostUnknown: If the service cannot be reached, or
            refuses.
        """
        try:
            reply, _uid = self._call(
                AskHost(call='host', what=what), ASK_BUDGET_S
            )
        except click.ClickException as exc:
            raise HostUnknown(exc.format_message()) from exc
        if not reply.ok:
            raise HostUnknown(f'the sbx service: {reply.error}')
        return reply
