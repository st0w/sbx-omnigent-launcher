"""What the sbx service does for each request."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

import click

from sbx_omnigent import sbx_cli
from sbx_omnigent.sbx_access.agent_vms import AgentVms, read_vm
from sbx_omnigent.sbx_access.config import Caller
from sbx_omnigent.sbx_access.gate_protocol import RunGate
from sbx_omnigent.sbx_access.gates import run_gate
from sbx_omnigent.sbx_access.host_facts import HostFacts, LocalHost
from sbx_omnigent.sbx_access.host_protocol import AskHost
from sbx_omnigent.sbx_access.host_service import answer_host
from sbx_omnigent.sbx_access.images import Images, build_image, image_state
from sbx_omnigent.sbx_access.protocol import (
    AnyRequest,
    BuildImage,
    CheckEgress,
    ImageState,
    ListSandboxes,
    Probe,
    ReadVm,
    Reply,
)
from sbx_omnigent.sbx_access.tree_protocol import ShareTree
from sbx_omnigent.sbx_access.tree_share import share_tree
from sbx_omnigent.sbx_access.uploads import Upload
from sbx_omnigent.sbx_access.vms import Vms, check_egress
from sbx_omnigent.vm_budget.listing import listed_sandboxes
from sbx_omnigent.vm_budget.record import BudgetError


@dataclass(frozen=True)
class Sbx:
    """
    The sbx work the service does, as the server's user.

    :param vms: Makes VMs for callers.
    :param probe: Refuses unless sbx answers.
    :param listed: The sandboxes sbx lists.
    :param images: Builds pipeline images for callers.
    :param agent_vms: Reads callers' agent VMs.
    :param host: Reads the facts about sbx's host callers ask for.
    """

    vms: Vms
    probe: Callable[[], None] = sbx_cli.require_responsive
    listed: Callable[[], frozenset[str]] = listed_sandboxes
    images: Images = field(default_factory=Images)
    agent_vms: AgentVms = field(default_factory=AgentVms)
    host: HostFacts = field(default_factory=LocalHost)


def answer(
    request: AnyRequest,
    caller: Caller,
    sbx: Sbx,
    upload: Upload | None = None,
) -> Reply:
    """
    Do what a request asks.

    :param request: The request.
    :param caller: Who asked.
    :param sbx: The sbx work.
    :param upload: What the caller sent after the request line, read
        only by a request that carries something; ``None`` for none.
    :returns: The reply, carrying sbx's refusal when it failed.
    """
    if isinstance(request, Probe):
        return _probe(sbx)
    if isinstance(request, ListSandboxes):
        return _listing(sbx)
    if isinstance(request, CheckEgress):
        return check_egress(request, caller, sbx.vms)
    if isinstance(request, ImageState):
        return image_state(request, sbx.images)
    if isinstance(request, BuildImage):
        return build_image(request, caller, sbx.vms, sbx.images)
    if isinstance(request, RunGate):
        return run_gate(request, upload, caller, sbx.vms)
    if isinstance(request, ReadVm):
        return read_vm(request, caller, sbx.agent_vms)
    if isinstance(request, AskHost):
        return answer_host(request, sbx.host)
    if isinstance(request, ShareTree):
        return share_tree(request, caller)
    return Reply(ok=True, project=caller.project)


def _probe(sbx: Sbx) -> Reply:
    """:returns: Whether sbx answers."""
    try:
        sbx.probe()
    except click.ClickException as exc:
        return Reply(ok=False, error=exc.format_message())
    return Reply(ok=True)


def _listing(sbx: Sbx) -> Reply:
    """:returns: The sandboxes sbx lists, sorted."""
    try:
        names = sbx.listed()
    except BudgetError as exc:
        return Reply(ok=False, error=str(exc))
    return Reply(ok=True, sandboxes=tuple(sorted(names)))
