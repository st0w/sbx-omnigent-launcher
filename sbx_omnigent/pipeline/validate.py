"""The checks across a whole config, once it has parsed."""

from __future__ import annotations

from sbx_omnigent import agy, claude, codex
from sbx_omnigent.pipeline import omnigent_rules
from sbx_omnigent.pipeline.bundles import _prompt_with_context
from sbx_omnigent.pipeline.checks import _validate_contract_checks
from sbx_omnigent.pipeline.errors import PipelineError
from sbx_omnigent.pipeline.model import (
    PipelineConfig,
    PipelineStage,
    _iter_stages,
)
from sbx_omnigent.pipeline.scans import _validate_scans


def _validate(config: PipelineConfig) -> None:
    """
    Cross-check stage references against declared agents + stage ids.

    Each check is its own function, run in this order, so the first
    problem reported is the same one it always was.

    :param config: The assembled config.
    :raises PipelineError: On an unknown agent/stage reference, a
        duplicate stage id, or an agent its harness cannot run.
    """
    seen_ids = _validate_stage_ids(config)
    _validate_stage_refs(config, seen_ids)
    _validate_contract_checks(config)
    _validate_scans(config)
    _validate_model_families(config)
    _validate_codex_efforts(config)
    _validate_agy_efforts(config)
    _validate_launch_sizes(config)


def _validate_stage_ids(config: PipelineConfig) -> set[str]:
    """
    Check stage ids are unique and every stage runs a declared agent.

    :param config: The assembled config.
    :returns: Every stage id, including ``parallel:`` sub-stages.
    :raises PipelineError: On a duplicate id or an unknown agent.
    """
    seen_ids: set[str] = set()

    def check_stage(stage: PipelineStage) -> None:
        for sub in stage.parallel:
            check_stage(sub)
        if stage.id in seen_ids:
            raise PipelineError(f'duplicate stage id {stage.id!r}')
        seen_ids.add(stage.id)
        if stage.parallel:
            return
        for agent in stage.run:
            if agent not in config.agents:
                raise PipelineError(
                    f'stage {stage.id!r} runs unknown agent {agent!r}'
                )

    for stage in config.stages:
        check_stage(stage)
    return seen_ids


def _validate_stage_refs(
    config: PipelineConfig, seen_ids: set[str]
) -> None:
    """
    Check every ``needs`` / ``on_block`` / ``from`` names a known stage.

    :param config: The assembled config.
    :param seen_ids: Every stage id, from :func:`_validate_stage_ids`.
    :raises PipelineError: On a reference to an unknown stage.
    """
    for stage in _iter_stages(config.stages):
        for ref, what in (
            *[(n, 'needs') for n in stage.needs],
            *([(stage.on_block, 'on_block')] if stage.on_block else []),
            *([(stage.from_branch, 'from')] if stage.from_branch else []),
            *([(stage.checks, 'checks')] if stage.checks else []),
            *([(stage.scans, 'scans')] if stage.scans else []),
        ):
            if ref not in seen_ids:
                raise PipelineError(
                    f'stage {stage.id!r} {what} references unknown '
                    f'stage {ref!r}'
                )


def _validate_model_families(config: PipelineConfig) -> None:
    """
    Refuse a pinned model its harness cannot run.

    Omnigent enforces this at session CREATE — the same
    `model_family_mismatch` is its own dispatch guard — which on a full
    cadre can be stage 6 of 8, ten microVMs into a run. Checking it here
    turns that into a parse error naming the offending agent, before
    anything is provisioned. Same reason as the duplicate-key and
    inert-provider work: a config that parses clean and dies later is
    the expensive kind of wrong.

    Agents with no ``model:`` are skipped: they run the bundle's own
    default, so there is nothing to check.

    :param config: The assembled config.
    :raises PipelineError: Naming the agent and the reason.
    """
    for agent_name, agent in config.agents.items():
        if not agent.model:
            continue
        reason = omnigent_rules.model_family_mismatch(
            agent_name, agent.harness, agent.model
        )
        if reason is not None:
            raise PipelineError(f'agent {agent_name!r}: {reason}')
        # A Claude agent's model rides in the mount sentinel to the
        # launcher, which puts it in the VM's /model picker; Omnigent
        # launches only a model the picker lists.
        if (
            agent.harness not in agy.AGY_HARNESSES
            and agent.harness not in codex.CODEX_HARNESSES
        ):
            try:
                claude.validate_custom_model(agent.model)
            except ValueError as exc:
                raise PipelineError(f'agent {agent_name!r}: {exc}') from exc


def _validate_codex_efforts(config: PipelineConfig) -> None:
    """
    Refuse a codex effort the launch args would leave out.

    It is interpolated into a ``-c`` config expression, so the gate is a
    closed allowlist, and an effort off it made the turn run at codex's
    default. The only sign was a read-back warning after the first turn
    (#53), so it is refused here instead of dropped there.

    :param config: The assembled config.
    :raises PipelineError: Naming the agent, its effort and the ladder.
    """
    for agent_name, agent in config.agents.items():
        if agent.effort is None or agent.harness not in codex.CODEX_HARNESSES:
            continue
        efforts = omnigent_rules.codex_efforts(agent_name, agent.effort)
        if agent.effort in efforts:
            continue
        raise PipelineError(
            f'agent {agent_name!r}: effort {agent.effort!r} is not one '
            f'codex is launched with ({", ".join(sorted(efforts))}); '
            "the turn would silently run at codex's default effort"
        )


def _validate_agy_efforts(config: PipelineConfig) -> None:
    """
    Refuse an ``effort:`` on an agy agent.

    agy's effort is the tier in its model id: ``agy models`` lists only
    ``gemini-3.8-flash-low``/``-medium``/``-high`` and the like. Its
    ``--effort`` flag sets the same thing, and agy refuses the two when
    they disagree. Nothing passes ``--effort`` to agy, and Omnigent
    treats the session's effort as informational, so ``effort: low`` on
    a ``-high`` model silently ran at high, and a value off agy's ladder
    failed every turn (#6).

    :param config: The assembled config.
    :raises PipelineError: Naming the agent and its effort, and saying
        where agy's effort is set instead.
    """
    for agent_name, agent in config.agents.items():
        if agent.effort is None or agent.harness not in agy.AGY_HARNESSES:
            continue
        raise PipelineError(
            f'agent {agent_name!r}: effort {agent.effort!r} is not '
            f"applied to agy. agy's effort is the tier in its model id "
            f'(e.g. gemini-3.8-flash-high); remove `effort:` and pick '
            f'the tier in `model:` (`agy models` lists them)'
        )


def _validate_launch_sizes(config: PipelineConfig) -> None:
    """
    Refuse a claude-native agent whose instructions cannot be launched.

    Its instructions are its role prompt plus the pipeline ``context:``
    (:func:`_prompt_with_context`), and Omnigent puts them on the tmux
    command line that starts Claude Code. Over
    :data:`claude.LAUNCH_INSTRUCTIONS_BUDGET` the terminal never starts,
    and the run failed minutes in with ``failed: None``, its cause in a
    log inside a VM that teardown deletes. codex-native writes its
    instructions to a file, and antigravity-native does not take them
    at launch, so only Claude is checked.

    :param config: The assembled config.
    :raises PipelineError: Naming the agent and where its bytes come
        from, when one is over the budget.
    """
    budget = claude.LAUNCH_INSTRUCTIONS_BUDGET
    context = config.context or ''
    for agent_name, agent in config.agents.items():
        if agent.harness not in claude.CLAUDE_NATIVE_HARNESSES:
            continue
        size = len(_prompt_with_context(agent.prompt, context).encode())
        if size <= budget:
            continue
        shared = len(context.encode())
        role = len(agent.prompt.rstrip().encode())
        raise PipelineError(
            f'agent {agent_name!r}: its instructions are {size:,} bytes, '
            f'over the {budget:,} a claude-native agent can launch with. '
            f'Omnigent passes them to Claude Code on its tmux command '
            f'line, and tmux refuses a command over about 16 KB, so the '
            f'terminal would never start. They are the role prompt '
            f'({role:,} bytes) plus the pipeline context ({shared:,} '
            f'bytes), which every agent carries. Shorten either, or move '
            f'material from `context:` into `task:`, which is sent as a '
            f'turn instead.'
        )
