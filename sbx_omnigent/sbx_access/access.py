"""
How a runner reaches sbx: itself, or through the sbx service.

A runner that runs as the server's user runs sbx itself, as every
runner did before the service. A runner of its own user has no sbx and
asks the service, named by ``--sbx-service``.
"""

from __future__ import annotations

from typing import Protocol

from sbx_omnigent import sbx_cli
from sbx_omnigent.sbx_access.client import ServiceAccess
from sbx_omnigent.vm_budget.listing import Listing, local_listing


class SbxAccess(Protocol):
    """The sbx work a runner does before it creates any VM."""

    def probe(self) -> None:
        """Refuse unless sbx answers."""

    def listing(self) -> Listing:
        """The sandboxes sbx lists, and whose they are."""


class DirectAccess:
    """sbx, run by this process."""

    def probe(self) -> None:
        """
        Refuse unless sbx answers.

        :raises click.ClickException: If it does not.
        """
        sbx_cli.require_responsive()

    def listing(self) -> Listing:
        """
        The sandboxes this user's sbx lists.

        :returns: Them.
        :raises BudgetError: If they cannot be listed.
        """
        return local_listing()


def sbx_access(service: str | None) -> SbxAccess:
    """
    The way this runner reaches sbx.

    :param service: The service's socket, or ``None`` to run sbx here.
    :returns: The access.
    """
    return DirectAccess() if service is None else ServiceAccess(service)
