"""The server's agents, current with the pipeline file before a run."""

from __future__ import annotations

import click

from sbx_omnigent import registered_agents
from sbx_omnigent.pipeline.bundles import bundle_digests
from sbx_omnigent.pipeline.errors import PipelineError
from sbx_omnigent.pipeline.model import PipelineConfig


def refuse_stale_agents(config: PipelineConfig, worktree_root: str) -> None:
    """
    Refuse a run whose agents differ from the ones the server holds.

    The server registers each agent's bundle (its prompt with the
    pipeline context, its harness and its skills) when it starts, and a
    run gets those bundles whatever the pipeline file says now. A
    prompt edited since the server started used to reach no run, and
    nothing said so. Refused in seconds, before any VM.

    :param config: The parsed pipeline.
    :param worktree_root: The runner's ``--worktree-root``, where the
        server recorded what it registered.
    :raises click.ClickException: If the record is missing or names
        another pipeline, or any agent was added, removed or changed
        since the server started.
    """
    try:
        record = registered_agents.read(worktree_root)
        current = bundle_digests(config)
    except (registered_agents.RegistrationError, PipelineError) as exc:
        raise click.ClickException(str(exc)) from exc
    restart = (
        'Restart the server with --pipeline pointing at this file: it '
        'registers the agents only when it starts.'
    )
    if record.pipeline != config.name:
        raise click.ClickException(
            f'the server registered the agents of pipeline '
            f'{record.pipeline!r}, not {config.name!r}. {restart}'
        )
    changed = sorted(
        name
        for name in current.keys() | record.agents.keys()
        if current.get(name) != record.agents.get(name)
    )
    if changed:
        raise click.ClickException(
            f'agent(s) {", ".join(changed)} differ from what the server '
            f'registered when it started: a prompt, the context, a '
            f'template, skills or a harness changed, or an agent was '
            f'added or removed. This run would get the old ones. {restart}'
        )
