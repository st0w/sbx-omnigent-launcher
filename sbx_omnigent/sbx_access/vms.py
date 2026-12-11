"""
The VMs the sbx service makes for its callers.

Each one is guarded the same way before sbx is asked for it:

- its name must be one the caller's project may make (see
  :mod:`sbx_omnigent.sbx_access.names`), so a caller cannot touch a
  sandbox of another project's, or of the server's;
- it is charged by taking over room the caller set aside for it (see
  :meth:`sbx_omnigent.vm_budget.ledger.Ledger.made_for`), so a caller
  cannot get a VM past the host's budget;
- what it may reach is the operator's allowlist, which the service
  reads from the server's ``worktree_root`` itself.

The service removes only a sandbox its own create made.
"""

from __future__ import annotations

import contextlib
import functools
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Protocol

from sbx_omnigent import egress, verify
from sbx_omnigent.sbx_access import names
from sbx_omnigent.sbx_access.config import Caller
from sbx_omnigent.sbx_access.protocol import CheckEgress, Reply, Verdict
from sbx_omnigent.vm_budget.ledger import Ledger
from sbx_omnigent.vm_budget.record import BudgetError

#: Charges a VM made for a uid to the room it set aside.
MadeFor = Callable[
    [int, str, str | None], contextlib.AbstractContextManager[None]
]


class CheckHosts(Protocol):
    """Runs an egress check: :func:`egress.check_declared_hosts`."""

    def __call__(
        self,
        *,
        name: str,
        hosts: Sequence[str],
        allowlist: Sequence[str],
        image: str,
    ) -> tuple[egress.HostVerdict, ...]:
        """See :func:`egress.check_declared_hosts`."""


class Verify(Protocol):
    """Runs the verify gate: :func:`verify.run_verification`."""

    def __call__(
        self,
        *,
        name: str,
        archive: str,
        script: str,
        demo_script: str | None,
        image: str,
        egress: tuple[str, ...],
        timeout_s: float,
        cpus: int | None,
        memory: str | None,
        user: str | None,
    ) -> verify.VerifyOutcome:
        """See :func:`verify.run_verification`."""


@dataclass(frozen=True)
class Vms:
    """
    What the service needs to make VMs.

    :param allowlist: Reads the operator's egress allowlist.
    :param made_for: Charges a VM made for a uid to its claim.
    :param check_hosts: Runs an egress check.
    :param gate: Runs the verify gate.
    :param scratch: Where a branch sent for the gate is written, in a
        private folder of its own; ``None`` for the system's temporary
        folder.
    """

    allowlist: Callable[[], tuple[str, ...]]
    made_for: MadeFor
    check_hosts: CheckHosts = egress.check_declared_hosts
    gate: Verify = verify.run_verification
    scratch: str | None = None

    @classmethod
    def at(cls, worktree_root: str) -> Vms:
        """
        The VM work over the server's ``worktree_root``.

        :param worktree_root: Where the server publishes its budget and
            allowlist, and keeps its worktrees: a branch sent for the
            gate is written there, on the disk sized for them.
        :returns: It.
        """
        ledger = Ledger(worktree_root)

        def made_for(
            uid: int, sandbox: str, memory: str | None
        ) -> contextlib.AbstractContextManager[None]:
            return ledger.made_for(uid, sandbox, memory=memory)

        return cls(
            allowlist=functools.partial(egress.read_policy, worktree_root),
            made_for=made_for,
            scratch=worktree_root,
        )


def check_egress(request: CheckEgress, caller: Caller, vms: Vms) -> Reply:
    """
    Ask sbx whether a VM scoped like the gate may reach each host.

    :param request: The check.
    :param caller: Who asked.
    :param vms: The VM work.
    :returns: A verdict per host, or why there are none.
    """
    if not names.is_callers(request.sandbox, 'egress-check', caller.project):
        return not_yours(request.sandbox, 'egress-check', caller)
    try:
        allowlist = vms.allowlist()
        with vms.made_for(caller.uid, request.sandbox, egress.CHECK_MEMORY):
            verdicts = vms.check_hosts(
                name=request.sandbox,
                hosts=request.hosts,
                allowlist=allowlist,
                image=request.image,
            )
    except (egress.PolicyError, egress.EgressCheckError, BudgetError) as exc:
        return Reply(ok=False, error=str(exc))
    return Reply(
        ok=True,
        verdicts=tuple(
            Verdict(host=v.host, allowed=v.allowed, reason=v.reason)
            for v in verdicts
        ),
    )


def not_yours(sandbox: str, kind: str, caller: Caller) -> Reply:
    """
    Refuse a sandbox name the caller's project may not make.

    :param sandbox: The name asked for.
    :param kind: The kind of VM asked for.
    :param caller: Who asked.
    :returns: The refusal.
    """
    return Reply(
        ok=False,
        error=(
            f'{sandbox!r} is not a name {caller.project!r} may give a '
            f'VM: it must be {kind}-{caller.project}-... and at most '
            f'{names.NAME_MAX} characters'
        ),
    )
