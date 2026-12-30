"""
Running one stage: its kind's runner, then the bookkeeping after it.

Each stage kind has a runner of its own (see
:mod:`sbx_omnigent.runner.stages`). This picks it, runs a parallel
stage's sub-stages side by side, skips what a resume finds done, and
after each stage records it complete, releases its sessions and saves
the run.
"""

from __future__ import annotations

import functools
from typing import TYPE_CHECKING

import click

from sbx_omnigent.runner.errors import _Blocked
from sbx_omnigent.runner.parsing.verdicts import check_finished
from sbx_omnigent.runner.prompts.checks import _CHECK_COMPLETE
from sbx_omnigent.runner.stage_kinds import is_planner, stage_kind

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from sbx_omnigent.pipeline.model import PipelineStage
    from sbx_omnigent.runner.briefing import Briefing
    from sbx_omnigent.runner.context import RunContext
    from sbx_omnigent.runner.forfeits import Forfeits
    from sbx_omnigent.runner.parallel import ParallelNodes
    from sbx_omnigent.runner.progress import RunProgress
    from sbx_omnigent.runner.review_book import ReviewBook
    from sbx_omnigent.runner.session_release import SessionRelease
    from sbx_omnigent.runner.status import RunStatus


class StageDispatch:
    """
    Runs a stage with its kind's runner and records it done.

    :param ctx: The run's shared context.
    :param completed: Stage ids whose stage FULLY completed, shared
        with the runner. The authority on what a resume may skip —
        deliberately not "has a branch", since a pre-warmed writer has
        a branch before it has ever run.
    :param runs: Each kind's runner, keyed by
        :func:`~sbx_omnigent.runner.stage_kinds.stage_kind`; a kind
        with none runs as ``'reader'``.
    :param status: The run's status record.
    :param progress: Where the run is.
    :param briefing: Reads the approved plan after a planner stage.
    :param forfeits: Lets a blocked review forfeit a candidate.
    :param parallel: Runs a parallel stage's sub-stages together.
    :param book: Review rounds and verdicts.
    :param release: Releases a stage's sessions once it is done.
    :param sample_disk: Records disk use at a stage boundary.
    :param save_state: Persists the run's state.
    """

    def __init__(
        self,
        ctx: RunContext,
        *,
        completed: set[str],
        runs: Mapping[str, Callable[[PipelineStage], None]],
        status: RunStatus,
        progress: RunProgress,
        briefing: Briefing,
        forfeits: Forfeits,
        parallel: ParallelNodes,
        book: ReviewBook,
        release: SessionRelease,
        sample_disk: Callable[[str], None],
        save_state: Callable[[], None],
    ) -> None:
        self._ctx = ctx
        self._completed = completed
        self._runs = runs
        self._status = status
        self._progress = progress
        self._briefing = briefing
        self._forfeits = forfeits
        self._parallel = parallel
        self._book = book
        self._release = release
        self._sample_disk = sample_disk
        self._save_state = save_state

    def exec_top_level(self, stage: PipelineStage) -> None:
        """
        Run a top-level stage; a blocked review may forfeit a candidate.

        :param stage: A stage from the pipeline's top-level list.
        :raises _Blocked: When the blocked review has no rival candidate
            left to carry the run.
        """
        planning = is_planner(stage, self._ctx.config)
        self._status.stage(
            stage.id, module=self._progress.module_id, planning=planning
        )
        try:
            self.exec_stage(stage)
        except _Blocked as exc:
            if stage.parallel or stage_kind(stage) != 'review':
                raise
            if not self._forfeits.forfeit_to_a_judge(stage, exc):
                raise
        if planning:
            self._status.plan(self._briefing.approved_plan())

    def rerun_stage(self, stage: PipelineStage) -> None:
        """
        Run *stage* again, its earlier completion cleared.

        :meth:`exec_stage` skips anything already recorded done.

        :param stage: The stage.
        """
        self._completed.discard(stage.id)
        self.exec_stage(stage)

    def exec_stage(self, stage: PipelineStage) -> None:
        """
        Run one stage, or a parallel stage's sub-stages side by side.

        :param stage: The stage.
        :raises _Blocked: When a review blocks and no candidate can
            forfeit in its place.
        """
        if stage.parallel:
            self._exec_parallel(stage)
            return
        if self._skip_as_completed(stage):
            return
        kind = stage_kind(stage)
        # No cap on how many nodes run at once: the host's VM budget
        # decides, since every VM waits for room on it (see
        # :mod:`sbx_omnigent.runner.vm_room`). A per-run cap of four
        # could not see the other runs on the host, so it bounded
        # nothing a second run did.
        run = self._runs.get(kind, self._runs['reader'])
        run(stage)
        with self._ctx.lock:
            self._completed.add(stage.id)
        # BEFORE the session release, so the sample sees the worktree
        # while the node is still whole. Off unless asked.
        self._sample_disk(f'stage-complete:{stage.id}')
        self._release.after_stage(stage, kind)
        # Checkpoint AS the run advances: a crash then costs only the
        # node that failed, not the approved plan behind it.
        self._save_state()

    def _exec_parallel(self, stage: PipelineStage) -> None:
        """
        Run a parallel stage's sub-stages at the same time.

        :param stage: A stage with ``parallel:`` sub-stages.
        :raises _Blocked: When a sub-stage's review blocks and no
            candidate can forfeit in its place.
        """
        # partial binds each node NOW; a bare closure over the loop
        # variable would hand every thread the last node.
        try:
            self._parallel(
                stage.id,
                [
                    (sub.id, functools.partial(self.exec_stage, sub))
                    for sub in stage.parallel
                ],
            )
        except _Blocked as exc:
            # Only a review gate raises this, and only one
            # candidate's review is in each sub-stage. `_parallel`
            # re-raises the first failure, so recover every
            # blocked sibling from the recorded verdicts rather
            # than that one exception.
            blocked = [exc] + [
                _Blocked(sub.id, self._book.rounds_spent(sub.id))
                for sub in stage.parallel
                if sub.id != exc.stage_id
                and (node := self._ctx.nodes.get(sub.id)) is not None
                and node.verdict == 'BLOCKING'
            ]
            if not self._forfeits.forfeit_blocked_reviews(stage, blocked):
                raise

    def _skip_as_completed(self, stage: PipelineStage) -> bool:
        """
        Whether a stage is skipped as already complete, saying why.

        A plan check is completed inside the plan stage's approval
        (#49), so reaching it afterwards is not a resume and says
        nothing. A contract check recorded complete without a reply
        that says it finished is NOT skipped: an older launcher recorded
        a pass for a check whose turn ended while it waited on a
        background test run, and that must not stand on resume.

        :param stage: The stage about to run.
        :returns: ``True`` to skip it.
        """
        if stage.id not in self._completed:
            return False
        target = (
            self._ctx.stage_by_id.get(stage.checks) if stage.checks else None
        )
        if target is not None and is_planner(target, self._ctx.config):
            return True
        node = self._ctx.nodes.get(stage.id)
        if target is not None and not check_finished(
            node.output if node is not None else None
        ):
            self._completed.discard(stage.id)
            self._ctx.nodes.pop(stage.id, None)
            click.echo(
                f'[resume] {stage.id}: recorded as complete, but its reply '
                f'never ended with {_CHECK_COMPLETE}, so it never finished. '
                f'Running it again.'
            )
            return False
        click.echo(f'[resume] skipping {stage.id} (already complete)')
        return True
