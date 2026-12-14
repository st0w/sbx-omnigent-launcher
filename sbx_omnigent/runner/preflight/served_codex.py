"""
Codex's credential, for a runner that reaches sbx through the sbx
service.

The server copies its own user's Codex access token into every Codex
agent VM; that user runs the sbx service too. A runner of its own user
holds no Codex credential, and checking one in its own home checked a
file no VM would get: it refused every run, though the server's login
was fine. It asks the service instead, before any VM, as a runner that
runs sbx itself checks its own: the token's expiry, then whether the
Codex server accepts the login.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

import click

from sbx_omnigent import codex
from sbx_omnigent.pipeline.model import PipelineConfig
from sbx_omnigent.runner.preflight.harnesses import codex_agent_names
from sbx_omnigent.sbx_access.host_facts import HostFacts


def require_served_codex(
    config: PipelineConfig,
    host: HostFacts,
    *,
    skip_login: bool,
    now: datetime | None = None,
    echo: Callable[[str], None] = click.echo,
) -> None:
    """
    Refuse a Codex pipeline unless the service user's login is usable.

    A no-op for a pipeline with no Codex agent.

    :param config: The parsed pipeline.
    :param host: The host sbx runs on, read through the service.
    :param skip_login: ``--skip-codex-check``: say the login was not
        checked against the Codex server, and do not ask. The expiry is
        checked whatever it says.
    :param now: Override for the clock (tests).
    :param echo: Output sink (injected in tests).
    :raises click.ClickException: If the service's user has no usable
        credential, its token has expired, the Codex server rejected
        its login, or the service cannot say.
    """
    names = codex_agent_names(config)
    if not names:
        return
    agents = f'this pipeline has Codex agent(s) ({", ".join(names)}) but'
    try:
        expires_at = host.codex_expiry()
    except codex.CodexAuthError as exc:
        raise click.ClickException(
            f'{agents} {exc}.\n{codex.relogin(codex.AS_SERVICE_USER)}'
        ) from exc
    try:
        warnings = [
            codex.judge_expiry(
                expires_at, now=now, where=codex.AS_SERVICE_USER
            ),
            _login(host, skip=skip_login),
        ]
    except codex.CodexAuthError as exc:
        raise click.ClickException(f'{agents} {exc}') from exc
    for warning in warnings:
        if warning:
            echo(f'[preflight] {warning}')


def _login(host: HostFacts, *, skip: bool) -> str | None:
    """
    Ask whether the Codex server accepts the service user's login.

    :param host: The host sbx runs on.
    :param skip: Do not ask.
    :returns: A warning, or ``None``.
    :raises codex.CodexLoginRejected: If it does not.
    """
    if skip:
        return (
            f'codex: {codex.SKIP_LOGIN_CHECK_FLAG}: the login was not '
            f'checked against the server.'
        )
    return host.codex_login()
