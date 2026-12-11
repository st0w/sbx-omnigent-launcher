"""The sbx service's VM work, faked: the budget, the allowlist, sbx."""

from __future__ import annotations

import contextlib
import os
import threading
from collections.abc import Iterator, Sequence

from sbx_omnigent import egress, image, verify
from sbx_omnigent.pipeline.errors import PipelineError
from sbx_omnigent.pipeline.image_spec import ImageSpec, tag_for
from sbx_omnigent.sbx_access.access import DirectAccess
from sbx_omnigent.sbx_access.images import Images, TagLocks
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
        #: Each gate's keyword arguments, ``archive`` replaced by the
        #: bytes it held and ``beside`` by what its folder held.
        self.gates: list[dict[str, object]] = []
        self.charged_while_gating: list[int] = []
        self.gate_error: verify.VerifyError | None = None
        self.outcome = verify.VerifyOutcome(
            ok=True, exit_code=0, output='all green',
            steps=(verify.StepOutcome(
                label='tests', command='(service side)', exit_code=0,
                output='all green', full_output='all green\n',
            ),),
        )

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

    def gate(self, **kw: object) -> verify.VerifyOutcome:
        archive = str(kw.pop('archive'))
        with open(archive, 'rb') as handle:
            kw['archive'] = handle.read()
        kw['beside'] = sorted(os.listdir(os.path.dirname(archive)))
        kw['mode'] = os.stat(archive).st_mode & 0o777
        kw['path'] = archive
        self.gates.append(kw)
        self.charged_while_gating.append(self.open)
        if self.gate_error is not None:
            raise self.gate_error
        return self.outcome

    def vms(self, scratch: str | None = None) -> Vms:
        return Vms(
            allowlist=self.allowlist,
            made_for=self.made_for,
            check_hosts=self.check_hosts,
            gate=self.gate,
            scratch=scratch,
        )


class FakeImages:
    """
    sbx's template store and image builds, as the service sees them.

    :ivar built_tags: The tags the store holds; a build adds its own.
    :ivar builds: The ``(tag, spec, name, egress)`` of each build.
    :ivar charged_while_building: How many VMs were charged during
        each build.
    :ivar hold: When set, each build waits for it before finishing.
    """

    def __init__(self, vms: FakeVms) -> None:
        self._vms = vms
        self.built_tags: set[str] = set()
        self.builds: list[
            tuple[str, ImageSpec, str, tuple[str, ...]]
        ] = []
        self.charged_while_building: list[int] = []
        self.tag_error: PipelineError | None = None
        self.build_error: image.ImageError | None = None
        self.hold: threading.Event | None = None
        self.started = threading.Event()
        self.locks = TagLocks()

    def tag(self, pipeline: str, spec: ImageSpec) -> str:
        if self.tag_error is not None:
            raise self.tag_error
        return tag_for(pipeline, spec)

    def built(self, tag: str) -> bool:
        return tag in self.built_tags

    def build(
        self,
        *,
        tag: str,
        spec: ImageSpec,
        name: str,
        egress: tuple[str, ...],
    ) -> None:
        self.builds.append((tag, spec, name, egress))
        self.charged_while_building.append(self._vms.open)
        self.started.set()
        if self.hold is not None:
            self.hold.wait(5)
        if self.build_error is not None:
            raise self.build_error
        self.built_tags.add(tag)

    def images(self) -> Images:
        return Images(
            tag=self.tag, built=self.built, build=self.build,
            locks=self.locks,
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
