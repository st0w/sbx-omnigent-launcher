"""What kind each stage is, and which writers nothing drives again."""

from __future__ import annotations

from sbx_omnigent.pipeline.model import (
    PipelineConfig,
    PipelineStage,
    Subtask,
    _iter_stages,
)
from sbx_omnigent.runner.records.reviews import ReviewRecord


def stage_kind(stage: PipelineStage) -> str:
    """
    What kind of stage *stage* is, from what it declares.

    The first match wins, in this order, because some stages declare
    more than one: a scan also names the writer it blocks back to, so
    it is checked before review.

    :param stage: The stage.
    :returns: ``'writer'``, ``'judge'``, ``'verify'``, ``'check'``,
        ``'scan'``, ``'review'`` or ``'reader'``.
    """
    if stage.write:
        return 'writer'
    if stage.selects:
        return 'judge'
    if stage.verifies:
        return 'verify'
    if stage.checks:
        return 'check'
    if stage.scans:
        return 'scan'
    if stage.gate or stage.on_block:
        return 'review'
    return 'reader'


def writer_is_terminal(
    config: PipelineConfig, stage_id: str
) -> bool:
    """
    Whether nothing in the DAG can drive this writer again.

    Exactly two things re-drive a writer: a review stage naming it in
    ``on_block``, and the verification gate, which loops back to the
    writer that produced the branch being published. A writer that is
    neither is finished the moment its stage completes — in the live
    agent cadre that is the TDD writer, which held a full guest from
    a few minutes into a module until it published, on a host already
    over-committed.

    Deliberately conservative wherever the gate's target cannot be
    named from the DAG alone: a pipeline that publishes "the last
    writer", or that publishes a JUDGE's pick (resolved only once the
    judge has run), could loop back to a writer this cannot identify,
    so in those shapes no writer counts as terminal.

    :param config: The parsed pipeline.
    :param stage_id: The writer stage's id, WITHOUT any chunk prefix.
    :returns: Whether its microVM can be freed when its stage ends.
    """
    stages = list(_iter_stages(config.stages))
    if any(s.on_block == stage_id for s in stages):
        return False
    want = config.publish.branch
    if want is None:
        return False
    target = next((s for s in stages if s.id == want), None)
    if target is None or stage_kind(target) != 'writer':
        return False
    return stage_id != want


def recorded_by_scan(
    rec: ReviewRecord, stage_by_id: dict[str, PipelineStage]
) -> bool:
    """
    Whether *rec* was recorded by a ``scans:`` stage.

    :param rec: A review record.
    :param stage_by_id: The run's stages, by id.
    :returns: ``True`` for a scan's record.
    """
    stage = stage_by_id.get(rec.stage)
    return stage is not None and stage.scans is not None


def is_planner(
    stage: PipelineStage, config: PipelineConfig
) -> bool:
    """
    Whether *stage*'s own agent is the shipped planner.

    :param stage: The stage.
    :param config: The parsed pipeline, which defines its agent.
    :returns: ``True`` when the stage's first agent uses the
        ``planner`` template.
    """
    return _uses_template(stage, config, 'planner')


def checks_a_planner(
    stage: PipelineStage, config: PipelineConfig
) -> bool:
    """
    Whether *stage* checks a planner's plan, alone or in a group.

    A plan check runs inside its plan's approval, so it belongs with
    the plan: a flat campaign's modules must not copy it, or each one
    checks the shared, approved plan again with nobody there to settle
    a dispute. A parallel group counts only when every stage in it
    checks a planner.

    :param stage: A top-level stage.
    :param config: The parsed pipeline, which defines the planners.
    :returns: ``True`` for a plan check or a group of them.
    """
    planners = {s.id for s in config.stages if is_planner(s, config)}
    if stage.parallel:
        return all(sub.checks in planners for sub in stage.parallel)
    return stage.checks in planners


def planner_node_id(
    config: PipelineConfig, module: Subtask | None
) -> str | None:
    """
    The node a module's planner ran as, else the run's planner.

    :param config: The parsed pipeline.
    :param module: The module, or ``None`` outside a campaign.
    :returns: ``<module>-<stage>`` in a per-module campaign, the
        planner stage's id otherwise, or ``None`` with no planner.
    """
    for stage in config.stages:
        if not is_planner(stage, config):
            continue
        if module is not None and config.subtasks:
            return f'{module.id}-{stage.id}'
        return stage.id
    return None


def is_test_writer(
    stage: PipelineStage, config: PipelineConfig
) -> bool:
    """
    Whether *stage*'s own agent is the shipped test writer.

    :param stage: The stage.
    :param config: The parsed pipeline, which defines its agent.
    :returns: ``True`` for the ``tdd-writer`` template.
    """
    return _uses_template(stage, config, 'tdd-writer')


def is_refactor(
    stage: PipelineStage, config: PipelineConfig
) -> bool:
    """
    Whether *stage*'s own agent is the shipped refactorer.

    :param stage: The stage.
    :param config: The parsed pipeline, which defines its agent.
    :returns: ``True`` for the ``refactoring`` template.
    """
    return _uses_template(stage, config, 'refactoring')


def _uses_template(
    stage: PipelineStage,
    config: PipelineConfig,
    template: str,
) -> bool:
    """
    Whether *stage*'s first agent uses *template*.

    :param stage: The stage.
    :param config: The parsed pipeline, which defines its agent.
    :param template: A shipped template's name, e.g. ``'planner'``.
    :returns: ``False`` for a stage that runs no agent.
    """
    if not stage.run:
        return False
    agent = config.agents.get(stage.run[0])
    return bool(agent and agent.template == template)
