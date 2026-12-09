"""The sbx service's VM work, faked: the budget, the allowlist, sbx."""

from __future__ import annotations

import contextlib
from collections.abc import Iterator, Sequence

from sbx_omnigent import egress
from sbx_omnigent.sbx_access.access import DirectAccess
from sbx_omnigent.sbx_access.vms import Vms
from sbx_omnigent.vm_budget.record import BudgetError


class FakeVms:
    """
    Records what the service asks, and answers as scripted.

    :ivar claimed: The ``(uid, sandbox, memory)`` each VM was charged
        to, in order.
    :ivar checked: The ``(name, hosts, allowlist, image)`` of each
        egress check.
    :ivar charged_while_checking: How many VMs were charged during
        each check.
    """

    def __init__(self) -> None:
        self.allow: tuple[str, ...] = ('pypi.org',)
        self.denied: frozenset[str] = frozenset()
        self.policy_error: egress.PolicyError | None = None
        self.budget_error: BudgetError | None = None
        self.check_error: egress.EgressCheckError | None = None
        self.claimed: list[tuple[int, str, str | None]] = []
        self.checked: list[
            tuple[str, tuple[str, ...], tuple[str, ...], str]
        ] = []
        self.open = 0
        self.charged_while_checking: list[int] = []

    def allowlist(self) -> tuple[str, ...]:
        if self.policy_error is not None:
            raise self.policy_error
        return self.allow

    @contextlib.contextmanager
    def made_for(
        self, uid: int, sandbox: str, memory: str | None
    ) -> Iterator[None]:
        if self.budget_error is not None:
            raise self.budget_error
        self.claimed.append((uid, sandbox, memory))
        self.open += 1
        try:
            yield
        finally:
            self.open -= 1

    def check_hosts(
        self,
        *,
        name: str,
        hosts: Sequence[str],
        allowlist: Sequence[str],
        image: str,
    ) -> tuple[egress.HostVerdict, ...]:
        self.checked.append((name, tuple(hosts), tuple(allowlist), image))
        self.charged_while_checking.append(self.open)
        if self.check_error is not None:
            raise self.check_error
        return tuple(
            egress.HostVerdict(host, host not in self.denied,
                               'denied' if host in self.denied else '')
            for host in hosts
        )

    def vms(self) -> Vms:
        return Vms(
            allowlist=self.allowlist,
            made_for=self.made_for,
            check_hosts=self.check_hosts,
        )


def direct_access(root: str, allow: Sequence[str] = ()) -> DirectAccess:
    """
    A runner's own sbx, over a root where the server published *allow*.

    :param root: A scratch folder, the server's ``worktree_root``.
    :param allow: The operator's egress allowlist.
    :returns: The access.
    """
    egress.publish_policy(root, tuple(allow))
    return DirectAccess(root)
