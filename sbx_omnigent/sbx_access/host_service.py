"""The sbx service answering what a runner asks about sbx's host."""

from __future__ import annotations

from typing import Literal

from sbx_omnigent import codex
from sbx_omnigent.sbx_access.host_facts import HostFacts
from sbx_omnigent.sbx_access.host_protocol import (
    AgyState,
    AskHost,
    CodexLogin,
    CodexState,
    DiskState,
)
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
    if request.what == 'codex':
        return _codex(host)
    if request.what == 'codex-login':
        return _codex_login(host)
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


def _codex(host: HostFacts) -> Reply:
    """
    When the Codex access token the server gives agent VMs expires.

    Only that moment is sent: never the credential, nor why it could
    not be read, which names a path under this user's home.

    :param host: The facts, read here.
    :returns: The credential's state.
    """
    try:
        expires_at = host.codex_expiry()
    except codex.CodexAuthError:
        return Reply(ok=True, codex=CodexState(found=False))
    stamp = None if expires_at is None else expires_at.timestamp()
    return Reply(ok=True, codex=CodexState(found=True, expires_at=stamp))


def _codex_login(host: HostFacts) -> Reply:
    """
    Whether the Codex server accepts this user's login.

    :param host: The facts, read here.
    :returns: ``ok``, ``rejected``, or ``unknown`` when ``codex doctor``
        could not say.
    """
    status: Literal['ok', 'rejected', 'unknown']
    try:
        warning = host.codex_login()
    except codex.CodexLoginRejected:
        status = 'rejected'
    else:
        status = 'ok' if warning is None else 'unknown'
    return Reply(ok=True, codex_login=CodexLogin(status=status))
