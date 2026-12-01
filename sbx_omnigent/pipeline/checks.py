"""Contract checks: what a ``checks:`` stage may name and read."""

from __future__ import annotations

from sbx_omnigent.pipeline.errors import PipelineError
from sbx_omnigent.pipeline.model import (
    PipelineConfig,
    PipelineStage,
    _iter_stages,
)

#: The keys that declare a stage kind other than a contract check.
_OTHER_KIND_KEYS = (
    'write', 'gate', 'on_block', 'selects', 'verifies', 'scans',
)


def _is_tests_stage(config: PipelineConfig, stage: PipelineStage) -> bool:
    """
    Whether *stage* writes the frozen suite: a test-writer writer.

    :param config: The assembled config.
    :param stage: The stage to classify.
    :returns: ``True`` for a writer that sets ``tests_only`` or whose
        agent uses the ``tdd-writer`` template.
    """
    if not stage.write or len(stage.run) != 1:
        return False
    agent = config.agents.get(stage.run[0])
    return stage.tests_only or (
        agent is not None and agent.template == 'tdd-writer'
    )


def is_plan_stage(config: PipelineConfig, stage: PipelineStage) -> bool:
    """
    Whether *stage* is a planner: a reader on the ``planner`` template.

    :param config: The assembled config.
    :param stage: The stage to classify.
    :returns: ``True`` for a single-agent, non-writing planner stage.
    """
    if stage.write or len(stage.run) != 1:
        return False
    agent = config.agents.get(stage.run[0])
    return agent is not None and agent.template == 'planner'


def _validate_contract_checks(config: PipelineConfig) -> None:
    """
    Refuse a ``checks:`` stage that could not check anything in time.

    A tests check is only worth its turn between the tests stage and the
    writers that build against it (#50). A plan check runs inside the
    plan stage's approval loop (#49), so nothing has to wait for it.
    Each refusal names the fix, so a misplaced check is found when the
    pipeline loads rather than after a run has spent the writers' turns
    anyway.

    :param config: The assembled config, its references already
        checked by :func:`_validate_stage_refs`.
    :raises PipelineError: On a check combined with another kind's
        key, run by more than one agent, aimed at something that is
        neither a tests stage nor a planner, not after its target, or a
        tests check that no writer waits for.
    """
    stages = _iter_stages(config.stages)
    by_id = {stage.id: stage for stage in stages}
    for stage in stages:
        if stage.checks is None:
            continue
        sid, target = stage.id, stage.checks
        other = [key for key in _OTHER_KIND_KEYS if getattr(stage, key)]
        if other:
            raise PipelineError(
                f'stage {sid!r}: checks cannot be combined with '
                f'{", ".join(other)}. A contract check is its own kind '
                f'of stage: read-only, driven once.'
            )
        if len(stage.run) != 1:
            raise PipelineError(
                f'stage {sid!r}: a contract check runs one agent, not '
                f'{len(stage.run)}.'
            )
        plan = is_plan_stage(config, by_id[target])
        if not plan and not _is_tests_stage(config, by_id[target]):
            raise PipelineError(
                f'stage {sid!r} checks {target!r}, which is neither a '
                f'tests stage nor a plan. It must name a writer whose '
                f'agent uses the tdd-writer template or that sets '
                f'tests_only: true, or a stage whose agent uses the '
                f'planner template.'
            )
        if target not in stage.needs:
            raise PipelineError(
                f'stage {sid!r} checks {target!r} but does not list it '
                f'in needs, so it could run before {target!r} has '
                f'written anything. Add {target!r} to its needs.'
            )
        if not plan and not any(s.write and sid in s.needs for s in stages):
            raise PipelineError(
                f'stage {sid!r}: no writer lists it in needs, so it would '
                f'run beside the writers and check nothing before they '
                f'build. Add {sid!r} to the needs of each writer that '
                f'builds against {target!r}.'
            )
