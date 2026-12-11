"""
agy's token, for a runner that reaches sbx through the sbx service.

An agy agent VM carries only a placeholder token; sbx swaps the real
one in on the wire, from a secret the harvester keeps fresh. The
harvester runs as the user who runs sbx. A runner of its own user has
no sbx, so a harvester it started could refresh nothing: it never
starts one. It reads the service user's harvester instead, waits for a
refresh it is due, and refuses a run when none is running.
"""

from __future__ import annotations

import time
from collections.abc import Callable

import click

from sbx_omnigent import agy
from sbx_omnigent.pipeline.model import PipelineConfig
from sbx_omnigent.runner.preflight.harnesses import agy_agent_names
from sbx_omnigent.sbx_access.host_facts import HostFacts

#: How long to wait for a running harvester's next refresh.
DEADLINE_S = 180.0

#: Seconds between looks at the harvest.
POLL_S = 2.0


def require_served_agy(
    config: PipelineConfig,
    host: HostFacts,
    *,
    deadline_s: float = DEADLINE_S,
    poll_s: float = POLL_S,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """
    Refuse an agy pipeline unless the service user keeps agy's token.

    A no-op for a pipeline with no agy agent.

    :param config: The parsed pipeline.
    :param host: The host sbx runs on, read through the service.
    :param deadline_s: How long to wait for a refresh.
    :param poll_s: Seconds between looks.
    :param sleep: Sleeper (injected in tests).
    :raises click.ClickException: If no harvester runs as the service's
        user, the service cannot say, or the token is not refreshed in
        time.
    """
    names = agy_agent_names(config)
    if not names:
        return
    agents = f'agent(s) {", ".join(names)}'
    if not host.harvester_running():
        raise click.ClickException(
            f'pipeline {config.name!r} runs antigravity-native {agents}, '
            f"whose token sbx swaps in from the harvest of the sbx "
            f"service's user, and no harvester is running as that user. "
            f'Start one as that user (`omni-sbx-agy harvest`), then '
            f're-run; this runner never starts one, since it has no sbx. '
            f'Pass --skip-agy-check if the harvester runs on another '
            f'host.'
        )
    waited = 0.0
    while True:
        age = host.harvest_age_s()
        if age is not None and age <= agy.MAX_SWAP_AGE_S:
            click.echo(
                "[agy] the sbx service's harvester is running and the "
                'swap secret is fresh.'
            )
            return
        if waited >= deadline_s:
            raise click.ClickException(
                f"the sbx service's agy harvester is running, but the "
                f'swap secret did not go fresh within {deadline_s:.0f}s, '
                f'so {agents} would fail to authenticate and hang until '
                f"the turn timeout. Check the harvester's log as the "
                f"service's user; a trusted box that cannot refresh "
                f"needs 'agy /login' run on it."
            )
        if not waited:
            click.echo(
                "[agy] the sbx service's harvester is running but the "
                'swap secret is stale; waiting for its next refresh.'
            )
        sleep(poll_s)
        waited += poll_s
