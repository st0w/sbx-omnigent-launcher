"""
How a runner reaches sbx: itself, or through the sbx service.

A runner that runs as the server's user runs sbx itself, as every
runner did before the service. A runner of its own user has no sbx and
asks the service, named by ``--sbx-service``.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Sequence
from typing import Protocol

from sbx_omnigent import egress, sbx_cli
from sbx_omnigent.sbx_access import names
from sbx_omnigent.sbx_access.client import ServiceAccess
from sbx_omnigent.vm_budget.ledger import Ledger
from sbx_omnigent.vm_budget.listing import Listing, local_listing


class SbxAccess(Protocol):
    """The sbx work a runner does for itself or has done for it."""

    def probe(self) -> None:
        """Refuse unless sbx answers."""

    def listing(self) -> Listing:
        """The sandboxes sbx lists, and whose they are."""

    def box_name(self, kind: str, *parts: str) -> str:
        """A unique name for a VM of *kind*."""

    def room(
        self,
        ledger: Ledger,
        sandbox: str,
        *,
        memory: str | None,
        waiting: Callable[[float], None] | None,
    ) -> contextlib.AbstractContextManager[None]:
        """Room on the budget for a VM made for this runner."""

    def check_egress(
        self, *, name: str, hosts: Sequence[str], image: str
    ) -> tuple[egress.HostVerdict, ...]:
        """sbx's verdict on each host, for a VM scoped like the gate."""


class DirectAccess:
    """
    sbx, run by this process.

    :param worktree_root: The server's ``sbx.worktree_root``, where it
        publishes its egress allowlist.
    """

    def __init__(self, worktree_root: str) -> None:
        self._root = worktree_root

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

    def box_name(self, kind: str, *parts: str) -> str:
        """
        A unique name for a VM of *kind*.

        :param kind: What it is for, e.g. ``"egress-check"``.
        :param parts: The rest of its stem.
        :returns: The name.
        """
        return names.box_name(kind, *parts)

    def room(
        self,
        ledger: Ledger,
        sandbox: str,
        *,
        memory: str | None,
        waiting: Callable[[float], None] | None,
    ) -> contextlib.AbstractContextManager[None]:
        """
        A lease for a VM this process makes and removes itself.

        :param ledger: The host's VM budget.
        :param sandbox: The VM's name.
        :param memory: Its ``--memory`` value.
        :param waiting: Told how long it has waited for room.
        :returns: The lease, held for the block.
        """
        return ledger.held(sandbox, memory=memory, waiting=waiting)

    def check_egress(
        self, *, name: str, hosts: Sequence[str], image: str
    ) -> tuple[egress.HostVerdict, ...]:
        """
        Ask sbx about each host, scoped by the operator's allowlist.

        :param name: The check sandbox's name.
        :param hosts: The pipeline's declared hosts.
        :param image: The image to make it from.
        :returns: One verdict per host.
        :raises EgressCheckError: If the allowlist cannot be read, or
            the check cannot run.
        """
        try:
            allowlist = egress.read_policy(self._root)
        except egress.PolicyError as exc:
            raise egress.EgressCheckError(str(exc)) from exc
        return egress.check_declared_hosts(
            name=name, hosts=hosts, allowlist=allowlist, image=image
        )


def sbx_access(service: str | None, worktree_root: str) -> SbxAccess:
    """
    The way this runner reaches sbx.

    :param service: The service's socket, or ``None`` to run sbx here.
    :param worktree_root: The server's ``sbx.worktree_root``.
    :returns: The access.
    """
    if service is None:
        return DirectAccess(worktree_root)
    return ServiceAccess(service)
