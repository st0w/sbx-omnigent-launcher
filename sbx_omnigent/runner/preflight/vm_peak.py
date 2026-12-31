"""
How many microVMs one pass through a pipeline holds at its peak.

The disk preflight multiplies this by what each VM needs (see
:mod:`sbx_omnigent.runner.preflight.disk`), so it models what the runner
actually stands up and frees: an undercount lets a run start that later
fills the host.
"""

from __future__ import annotations

from sbx_omnigent.pipeline.model import PipelineConfig, PipelineStage
from sbx_omnigent.runner.stage_kinds import stage_kind, writer_is_terminal


def max_concurrent_vms(
    config: PipelineConfig, *, reclaim: bool = True
) -> int:
    """
    How many microVMs one pass through the DAG stands up at once.

    One VM per node, and one per reviewer agent in a review stage, whose
    reviewers run side by side. Campaign runs loop this same set per
    chunk and dispose each chunk's VMs as it publishes (see
    :meth:`~sbx_omnigent.runner.campaign.Campaign._release_sessions`),
    so a pass is also the campaign's peak — unless ``--keep``
    suppresses that reclaim (see
    :func:`~sbx_omnigent.runner.preflight.disk.preflight_disk`).

    The peak is every HELD VM plus the busiest single stage:

    - A writer a review gate or the verification gate can loop back to
      is held to publish, so the fix turn inherits its context (see
      :func:`writer_is_terminal`). Held writers are counted for the
      whole pass, even before they start: never an undercount.
    - Everything else is freed when its own stage completes (see
      :meth:`~sbx_omnigent.runner.session_release.SessionRelease.after_stage`
      and, for reviewers, the review stage itself). Top-level stages
      run one after another, so those come and go one stage at a time,
      each beside the held writers: the busiest stage counts.
    - The nodes of a ``parallel:`` block run at the same time (see
      :meth:`~sbx_omnigent.runner.stage_dispatch.StageDispatch.exec_stage`),
      so a block's nodes count together as one stage.

    Until 2026-12-30 this counted only the largest single review stage,
    from when a ``parallel:`` block's children ran one at a time. It
    undercounted a block of review gates, and a judge, reader or check
    running beside held writers was not counted at all.

    :param config: The parsed pipeline.
    :param reclaim: Whether finished VMs are freed (false under
        ``--keep``, where every node of every round accumulates).
    :returns: The peak concurrent VM count.
    """
    if reclaim:
        total = _held(config) + _busiest_stage(config)
    else:
        total = sum(
            _vms(node) for stage in config.stages for node in _nodes(stage)
        )
    if config.verify is not None:
        # The pre-publish gate stands up one more sandbox, alongside the
        # chunk's nodes (they are disposed at publish, which is AFTER).
        total += 1
    return total


def _nodes(stage: PipelineStage) -> tuple[PipelineStage, ...]:
    """
    The nodes one top-level stage stands up.

    :param stage: A stage from the pipeline's top-level list.
    :returns: Its ``parallel:`` children, or the stage itself; only
        those that run an agent.
    """
    return tuple(node for node in stage.parallel or (stage,) if node.run)


def _vms(node: PipelineStage) -> int:
    """
    How many microVMs one node stands up.

    :param node: A node that runs an agent.
    :returns: One per reviewer for a review stage, else one.
    """
    return len(node.run) if stage_kind(node) == 'review' else 1


def _freed_when_done(config: PipelineConfig, node: PipelineStage) -> bool:
    """
    Whether *node*'s microVMs are freed when its own stage completes.

    :param config: The parsed pipeline.
    :param node: A node that runs an agent.
    :returns: False only for a node held to publish: a writer a gate can
        re-drive, or a ``verifies:`` stage.
    """
    kind = stage_kind(node)
    if kind == 'writer':
        return writer_is_terminal(config, node.id)
    return kind in ('review', 'reader', 'judge', 'check', 'scan')


def _held(config: PipelineConfig) -> int:
    """
    How many microVMs are held for the whole pass.

    :param config: The parsed pipeline.
    :returns: The VMs of every node not freed when its stage completes.
    """
    return sum(
        _vms(node)
        for stage in config.stages
        for node in _nodes(stage)
        if not _freed_when_done(config, node)
    )


def _busiest_stage(config: PipelineConfig) -> int:
    """
    The most short-lived microVMs any one top-level stage stands up.

    :param config: The parsed pipeline.
    :returns: The largest sum, over one stage's nodes, of the VMs freed
        when that stage completes.
    """
    return max(
        (
            sum(
                _vms(node)
                for node in _nodes(stage)
                if _freed_when_done(config, node)
            )
            for stage in config.stages
        ),
        default=0,
    )
