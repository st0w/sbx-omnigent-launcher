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

import click

from sbx_omnigent import egress, image, sbx_cli, verify
from sbx_omnigent.gate_job import GateJob, run_here
from sbx_omnigent.pipeline.errors import PipelineError
from sbx_omnigent.pipeline.image_spec import ImageSpec, tag_for
from sbx_omnigent.sbx_access import names
from sbx_omnigent.sbx_access.client import ServiceAccess
from sbx_omnigent.sbx_access.host_facts import HostFacts, LocalHost
from sbx_omnigent.sbx_access.recipes import ImageStatus
from sbx_omnigent.sbx_access.vm_reads import LocalReads, VmReads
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

    def image_status(self, pipeline: str, spec: ImageSpec) -> ImageStatus:
        """The tag *spec* is built as, and whether it is built."""

    def build_image(
        self, *, name: str, pipeline: str, spec: ImageSpec
    ) -> str:
        """Build *spec* unless it is built by then; its tag."""

    def run_gate(
        self, *, name: str, workspace: str, job: GateJob
    ) -> verify.VerifyOutcome:
        """Run the verify gate on the branch in *workspace*."""

    def vm_reads(self) -> VmReads:
        """How this runner reads its agents' VMs."""

    def host(self) -> HostFacts:
        """How this runner reads the host sbx runs on."""

    def share_tree(self, path: str) -> None:
        """Make sure this runner can change what its VMs wrote."""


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

    def image_status(self, pipeline: str, spec: ImageSpec) -> ImageStatus:
        """
        The tag *spec* is built as, and whether it is built.

        A build under way elsewhere holds the build lock; it is waited
        for, without room set aside, then let go.

        :param pipeline: The pipeline's name.
        :param spec: Its ``image:`` block.
        :returns: The tag, and whether sbx holds it.
        :raises ImageError: If a plugin cannot be read, or sbx cannot
            list its templates.
        """
        tag = _tag(pipeline, spec)
        held = image.try_build_lock(self._root)
        if held is None:
            click.echo(f'[image] {tag} is being built elsewhere; waiting.')
            held = image.acquire_build_lock(self._root)
        try:
            return ImageStatus(tag, image.image_built(tag))
        finally:
            image.release_build_lock(held)

    def build_image(
        self, *, name: str, pipeline: str, spec: ImageSpec
    ) -> str:
        """
        Build *spec* unless it is built by then, scoped like the gate.

        :param name: The build sandbox's name, from :meth:`box_name`.
        :param pipeline: The pipeline's name.
        :param spec: Its ``image:`` block.
        :returns: Its tag.
        :raises ImageError: If the allowlist or a plugin cannot be
            read, or the build fails.
        """
        tag = _tag(pipeline, spec)
        try:
            allowlist = egress.read_policy(self._root)
        except egress.PolicyError as exc:
            raise image.ImageError(str(exc)) from exc
        image.ensure_image(
            tag=tag, spec=spec, name=name, egress=allowlist,
            worktree_root=self._root,
        )
        return tag

    def run_gate(
        self, *, name: str, workspace: str, job: GateJob
    ) -> verify.VerifyOutcome:
        """
        Run the gate in a VM made here, with *workspace* mounted.

        :param name: The gate's sandbox name, from :meth:`box_name`.
        :param workspace: The clean clone of the branch.
        :param job: The gate.
        :returns: What the gate found.
        :raises VerifyError: If the gate cannot run.
        """
        return run_here(name, workspace, job)

    def vm_reads(self) -> VmReads:
        """
        :returns: Reads made with this process's own sbx.
        """
        return LocalReads()

    def host(self) -> HostFacts:
        """
        :returns: The host's facts, read by this process's user.
        """
        return LocalHost()

    def share_tree(self, path: str) -> None:
        """
        Nothing to do: this process's user is the one sbx writes as.

        :param path: The tree.
        """


def _tag(pipeline: str, spec: ImageSpec) -> str:
    """
    The tag *spec* is built as, from this user's plugin installs.

    :param pipeline: The pipeline's name.
    :param spec: Its ``image:`` block.
    :returns: The tag.
    :raises ImageError: If a listed plugin cannot be read.
    """
    try:
        return tag_for(pipeline, spec)
    except PipelineError as exc:
        raise image.ImageError(str(exc)) from exc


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
