"""Each declared agent, made a namespaced Omnigent bundle."""

from __future__ import annotations

import hashlib
import shutil
from pathlib import Path

import yaml

from sbx_omnigent.pipeline.errors import PipelineError
from sbx_omnigent.pipeline.model import (
    PipelineAgent,
    PipelineConfig,
    _sanitize,
)
from sbx_omnigent.pipeline.yaml_io import _BlockDumper


def namespaced_agent_name(pipeline_name: str, agent_name: str) -> str:
    """
    The registered agent name for a pipeline role (collision-safe).

    Namespacing keeps an inline role from upserting a shipped bundle of
    the same name (registration keys on name).

    :param pipeline_name: Sanitized pipeline name.
    :param agent_name: Author-facing agent key.
    :returns: e.g. ``'pl-mixed-models-build'``.
    """
    return f'pl-{_sanitize(pipeline_name)}-{_sanitize(agent_name)}'


def _prompt_with_context(prompt: str, context: str | None) -> str:
    """
    Bake the pipeline-wide project context into a role prompt.

    A pipeline-level ``context:`` is appended to EVERY agent's system
    prompt once, at materialize time, so shared project guidance rides
    in the stable (cacheable) system prefix rather than being re-sent in
    every turn's user message — smaller for multi-turn agents (the
    interactive planner, loop-backs), identical for single-turn ones,
    never larger. It is appended after the role prompt as a clearly
    delimited section so the agent's role identity stays primary.

    :param prompt: The agent's role prompt (template or inline).
    :param context: The pipeline ``context:`` text, or ``None``.
    :returns: The prompt, with the context section appended when set.
    """
    if not context:
        return prompt
    return (
        f'{prompt.rstrip()}\n\n'
        '--- Project context (applies to every agent in this pipeline) '
        f'---\n{context}'
    )


def _bundle_config_yaml(
    spec_name: str, agent: PipelineAgent, context: str | None = None
) -> str:
    """
    Render a minimal, valid agent ``config.yaml`` for one role.

    Model/effort are intentionally OMITTED — the runner pins them per
    session at create (native harnesses ignore a spec model). The
    pipeline-wide *context* is baked into the prompt here (see
    :func:`_prompt_with_context`).

    :param spec_name: The namespaced agent name.
    :param agent: The parsed agent.
    :param context: Pipeline-wide project context to bake into the
        prompt, or ``None``.
    :returns: YAML text.
    """
    doc = {
        'spec_version': 1,
        'name': spec_name,
        'description': (
            f'Pipeline agent {agent.name!r} '
            f'(harness {agent.harness}). Auto-materialized; do not edit.'
        ),
        'executor': {
            'type': 'omnigent',
            'config': {'harness': agent.harness},
        },
        'prompt': _prompt_with_context(agent.prompt, context),
        'os_env': {
            'type': 'caller_process',
            'cwd': '.',
            'sandbox': {'type': 'none'},
        },
    }
    return yaml.dump(
        doc,
        Dumper=_BlockDumper,
        sort_keys=False,
        allow_unicode=True,
        default_flow_style=False,
    )


def materialize_agents(
    config: PipelineConfig, dest_root: str | Path
) -> dict[str, str]:
    """
    Write each agent to a namespaced bundle dir under *dest_root*.

    Each dir gets a ``config.yaml`` (prompt + harness + os_env); when
    the agent declares ``skills:``, a copied ``skills/`` subtree. The
    server registers these dirs at startup (Stage 1 wiring), yielding
    stable ``builtin_agent_id(name)`` ids the runner binds.

    :param config: The parsed pipeline.
    :param dest_root: Directory to write bundle dirs into (created if
        absent). Existing per-agent dirs are replaced.
    :returns: ``{agent_name: namespaced_spec_name}`` for id resolution.
    :raises PipelineError: On a filesystem error writing a bundle.
    """
    root = Path(dest_root)
    root.mkdir(parents=True, exist_ok=True)
    mapping: dict[str, str] = {}
    for agent in config.agents.values():
        spec_name = namespaced_agent_name(config.name, agent.name)
        bundle_dir = root / spec_name
        try:
            if bundle_dir.exists():
                shutil.rmtree(bundle_dir)
            bundle_dir.mkdir(parents=True)
            (bundle_dir / 'config.yaml').write_text(
                _bundle_config_yaml(spec_name, agent, config.context),
                encoding='utf-8',
            )
            if agent.skills_dir is not None:
                shutil.copytree(
                    agent.skills_dir, bundle_dir / 'skills'
                )
        except OSError as exc:
            raise PipelineError(
                f'failed to materialize agent {agent.name!r}: {exc}'
            ) from exc
        mapping[agent.name] = spec_name
    return mapping


def bundle_digests(config: PipelineConfig) -> dict[str, str]:
    """
    A fingerprint of each agent's bundle, as the server registers it.

    The server registers bundles once, at startup, so a prompt edited
    after that is not the prompt a run gets. The server publishes these
    fingerprints when it registers the bundles, and the runner compares
    them with its own before a run starts. Each covers everything
    :func:`materialize_agents` writes: the prompt with the pipeline
    context baked in, the harness, and every file under ``skills:``.
    Model and effort are not in a bundle (the runner pins them per
    session), so changing them changes no fingerprint.

    :param config: The parsed pipeline.
    :returns: ``{agent_name: sha256 hex}``.
    :raises PipelineError: If a skills file cannot be read.
    """
    return {
        agent.name: _bundle_digest(config, agent)
        for agent in config.agents.values()
    }


def _bundle_digest(config: PipelineConfig, agent: PipelineAgent) -> str:
    """
    One agent's fingerprint: see :func:`bundle_digests`.

    Each file is hashed as its path and its bytes, each preceded by its
    length, so no two different bundles hash alike.

    :param config: The parsed pipeline.
    :param agent: The agent.
    :returns: The sha256 hex digest.
    :raises PipelineError: If a skills file cannot be read.
    """
    spec_name = namespaced_agent_name(config.name, agent.name)
    files = [(
        'config.yaml',
        _bundle_config_yaml(spec_name, agent, config.context).encode(),
    )]
    if agent.skills_dir is not None:
        try:
            files.extend(
                (f'skills/{path.relative_to(agent.skills_dir).as_posix()}',
                 path.read_bytes())
                for path in sorted(agent.skills_dir.rglob('*'))
                if path.is_file()
            )
        except OSError as exc:
            raise PipelineError(
                f'cannot read the skills of agent {agent.name!r}: {exc}'
            ) from exc
    digest = hashlib.sha256()
    for name, data in files:
        for part in (name.encode(), data):
            digest.update(len(part).to_bytes(8, 'big'))
            digest.update(part)
    return digest.hexdigest()
