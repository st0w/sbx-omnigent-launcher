"""The reader stage: a read-only producer, planners included.

A reader mounts a tree read-only and emits text used downstream as
context. A planner is the reader whose text becomes the design: a human
approves it in the planner's session, or, unattended, its settled reply
is checked and taken as it stands.
"""

from __future__ import annotations

import click

from sbx_omnigent.pipeline.model import PipelineStage
from sbx_omnigent.runner.context import RunContext
from sbx_omnigent.runner.disputes import Disputes
from sbx_omnigent.runner.ledger import DecisionLedger
from sbx_omnigent.runner.lineage import seed_from
from sbx_omnigent.runner.parsing.plans import parse_subtasks
from sbx_omnigent.runner.plan_approval.approval import PlanApproval
from sbx_omnigent.runner.plan_approval.restored import Settled
from sbx_omnigent.runner.progress import RunProgress
from sbx_omnigent.runner.reader_turns import ReaderTurns
from sbx_omnigent.runner.records.results import NodeResult
from sbx_omnigent.runner.session_driver import SessionDriver
from sbx_omnigent.runner.stage_kinds import is_planner
from sbx_omnigent.runner.stages.writer import WriterStage


class ReaderStage:
    """
    Run a reader, and settle a planner's plan.

    :param ctx: The run.
    :param progress: The module being planned, the plan of record and
        the chunk list.
    :param driver: Creates the reader's session and drives its turn.
    :param disputes: Stops the run on a reader's or a plan's dispute.
    :param ledger: Seeded before a planner's turn; records what a
        module's plan settled for later modules.
    :param writer: Pre-warms the writers while a human reviews the plan.
    :param plan: Holds the run until the plan is approved, and checks
        it.
    :param turns: What the reader is told.
    :param interactive: Whether a human approves the plan in the
        planner's session.
    :param resume: Whether this is a ``--resume``, whose reader
        replaces the clone an earlier attempt left.
    """

    def __init__(
        self,
        ctx: RunContext,
        *,
        progress: RunProgress,
        driver: SessionDriver,
        disputes: Disputes,
        ledger: DecisionLedger,
        writer: WriterStage,
        plan: PlanApproval,
        turns: ReaderTurns,
        interactive: bool,
        resume: bool,
    ) -> None:
        self.ctx = ctx
        self._progress = progress
        self._driver = driver
        self._disputes = disputes
        self._ledger = ledger
        self._writer = writer
        self._plan = plan
        self._turns = turns
        self._interactive = interactive
        self._resume = resume

    def run(self, stage: PipelineStage) -> None:
        """
        Drive a reader's one turn on a read-only clone.

        :param stage: The reader stage.
        :raises PipelineRunError: On a dispute, or a plan that is not
            one.
        """
        wt = self.ctx.worktrees.create_node_worktree(
            self.ctx.run_id, stage.id,
            from_node=seed_from(stage, self.ctx.nodes),
            replace=self._resume,
        )
        planner = is_planner(stage, self.ctx.config)
        if planner:
            # BEFORE the instruction is built: the ledger block is
            # assembled from the ledger, so seeding after would hand
            # this planner an empty one.
            self._ledger.seed_from(wt)
        # A resume takes a plan an earlier attempt settled straight to
        # approval, rather than planning it again from scratch.
        settled = (
            self._plan.restored(stage)
            if planner and self._resume and self._interactive
            else None
        )
        session = self._driver.create(stage.run[0], wt, 'ro', stage.id)
        out = (
            self._driver.drive(session, self._turns.instruction(stage))
            if settled is None
            else settled.version.text
        )
        node = NodeResult(
            stage.id, 'reader', worktree=wt, session=session, output=out
        )
        self.ctx.nodes[stage.id] = node
        if planner:
            self._settle_plan(stage, node, session, out, settled)
        else:
            self._disputes.halt_on_reader(stage)

    def _settle_plan(
        self,
        stage: PipelineStage,
        node: NodeResult,
        session: str,
        out: str,
        settled: Settled | None,
    ) -> None:
        """
        Make a planner's output the plan, approved or checked.

        :param stage: The planner stage.
        :param node: Its node, whose output becomes the plan.
        :param session: The planner's session.
        :param out: Its first reply.
        :param settled: The version an earlier attempt settled, taken
            to approval as it stands; ``None`` to plan.
        :raises PipelineRunError: On a plan check's dispute, unattended.
        """
        in_module = self._progress.active_subtask is not None
        if self._interactive:
            # The up-front planner posted its questions; the human
            # replies in the UI while these writer VMs boot, so they
            # are warm the instant the plan is approved. A per-module
            # planner runs inside the loop — its (namespaced) writers
            # aren't pre-warmable here, so it just awaits approval.
            if not in_module and self.ctx.config.prewarm:
                self._writer.prewarm()
            node.output = self._plan.await_approval(
                session, stage, settled=settled
            )
        else:
            # Unattended: an agy planner's reply lags its single turn,
            # so a turn can return empty under load — leaving the plan
            # unshared and uncommitted. Read the SETTLED session for
            # the final plan (the same settled-capture the interactive
            # consolidation turn uses).
            self.ctx.sessions.wait_for_session_idle(session)
            node.output = self.ctx.sessions.read_latest_reply(session) or out
            # Nobody is in the session to settle a dispute, so one can
            # only stop the run.
            self._disputes.halt_on_plan(
                stage, self._plan.check(stage, node.output)
            )
        if in_module:
            # Per-module: this planner's design reaches THIS module's
            # builders via the briefing (needs the planner node) and
            # is committed per-module in Campaign._publish — it never
            # overwrites the human module list nor the plan of record.
            # What it CAN contribute beyond its own module is the
            # decisions it settled that bind later ones.
            self._ledger.record_decisions(
                self._progress.module_id, node.output
            )
            return
        # Flat/single-pass: the up-front planner's final output is THE
        # plan of record (shared with builders, committed on publish)
        # and carries the ordered chunk list.
        self._progress.plan_of_record = node.output
        self._progress.subtasks = parse_subtasks(node.output)
        if self._progress.subtasks:
            ids = ', '.join(s.id for s in self._progress.subtasks)
            click.echo(
                f'[plan] {len(self._progress.subtasks)} subtask(s) '
                f'proposed: {ids}'
            )
