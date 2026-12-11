"""The sbx service answering what a runner asks about sbx's host."""

from __future__ import annotations

from sbx_omnigent.sbx_access.host_facts import HostFacts
from sbx_omnigent.sbx_access.host_protocol import AgyState, AskHost, DiskState
from sbx_omnigent.sbx_access.protocol import Reply


def answer_host(request: AskHost, host: HostFacts) -> Reply:
    """
    Read one fact about the host, as the user who runs sbx.

    :param request: What is asked.
    :param host: The facts, read here.
    :returns: The fact, or why it cannot be read.
    """
    if request.what == 'agy':
        return Reply(
            ok=True,
            agy=AgyState(
                age_s=host.harvest_age_s(), running=host.harvester_running()
            ),
        )
    try:
        free = host.free_bytes()
    except OSError as exc:
        return Reply(
            ok=False, error=f'cannot measure the disk sbx uses: {exc}'
        )
    layers, layer_bytes = host.store_layers()
    return Reply(
        ok=True,
        disk=DiskState(free=free, layers=layers, layer_bytes=layer_bytes),
    )
