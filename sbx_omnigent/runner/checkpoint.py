"""
A run's checkpoint: what it saves as it goes, and what a resume reads.

Committed work survives a crash on its own, on a hub branch. What does
not is the bookkeeping spread across the runner's parts: the stages
done, the plan of record, the reviews, the sessions still up. This
gathers it into one snapshot (see :mod:`sbx_omnigent.runner.state`),
writes it as the run advances, and hands it back to each part on a
resume.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import click

from sbx_omnigent.runner import state
from sbx_omnigent.runner.plan_approval.resumed import (
    confirm_resumed,
    resumed_plans,
)

if TYPE_CHECKING:
    from sbx_omnigent.runner.context import RunContext
    from sbx_omnigent.runner.harness_record import HarnessRecord
    from sbx_omnigent.runner.ledger import DecisionLedger
    from sbx_omnigent.runner.plan_approval.approval import PlanApproval
    from sbx_omnigent.runner.plan_approval.source import FinalGate
    from sbx_omnigent.runner.progress import RunProgress
    from sbx_omnigent.runner.publish import Publisher
    from sbx_omnigent.runner.review_book import ReviewBook
    from sbx_omnigent.runner.session_disposal import SessionDisposal
    from sbx_omnigent.runner.session_registry import SessionRegistry
    from sbx_omnigent.runner.session_release import SessionRelease
    from sbx_omnigent.runner.triage import FindingTriage


class RunCheckpoint:
    """
    Saves the run's bookkeeping and restores it on a resume.

    :param ctx: The run's shared context.
    :param completed: Stage ids whose stage FULLY completed, shared
        with the runner; a restore refills it in place.
    :param progress: Where the run is: plan, chunks, modules.
    :param registry: The run's sessions.
    :param ledger: Decisions and referrals.
    :param triage: Finding dispositions and blocking claims.
    :param harness: The harness versions each session ran.
    :param book: Reviews, verdicts and picks.
    :param release: What reader turns said before their sessions went.
    :param plan: Plan versions and approvals.
    :param publisher: What has been published.
    :param disposal: Disposes the sessions an earlier attempt left.
    :param final_gate: Where a settled plan's approval is checked
        again on a resume; ``None`` when the session has the last word.
    """

    def __init__(
        self,
        ctx: RunContext,
        *,
        completed: set[str],
        progress: RunProgress,
        registry: SessionRegistry,
        ledger: DecisionLedger,
        triage: FindingTriage,
        harness: HarnessRecord,
        book: ReviewBook,
        release: SessionRelease,
        plan: PlanApproval,
        publisher: Publisher,
        disposal: SessionDisposal,
        final_gate: FinalGate | None,
    ) -> None:
        self._ctx = ctx
        self._completed = completed
        self._progress = progress
        self._registry = registry
        self._ledger = ledger
        self._triage = triage
        self._harness = harness
        self._book = book
        self._release = release
        self._plan = plan
        self._publisher = publisher
        self._disposal = disposal
        self._final_gate = final_gate

    def restore(self) -> None:
        """
        Restore a previous attempt's bookkeeping.

        What is restored, and what is refused, is
        :func:`sbx_omnigent.runner.state.decode`'s to decide. The active
        module is not restored: the campaign loop sets it again as it
        reaches each module.

        :raises PipelineRunError: If there is no state to resume, it
            was written by an incompatible version, or a finished plan's
            approval on GitHub does not hold.
        """
        run_id = self._ctx.run_id
        restored = state.decode(
            self._ctx.worktrees.read_run_state(run_id), run_id
        )
        self._completed.clear()
        self._completed.update(restored.completed)
        self._progress.completed_chunks = restored.completed_chunks
        self._publisher.chunk_publishes = restored.chunk_publishes
        self._book.reviewed_ok = restored.reviewed_ok
        self._registry.stale = restored.sessions
        self._ledger.decisions = restored.decisions
        self._ledger.referrals = restored.referrals
        self._triage.dispositions = restored.dispositions
        self._triage.blocking_claims = restored.blocking_claims
        self._harness.recorded = restored.harness_versions
        self._book.reviews = restored.reviews
        self._release.reader_turns = restored.reader_turns
        self._plan.history = restored.plan_history
        self._plan.approvals = restored.plan_approvals
        self._plan.settled = restored.plan_settled
        self._book.picks = restored.picks
        self._progress.plan_of_record = restored.plan_of_record
        self._publisher.published = restored.published
        self._progress.last_branch_node = restored.last_branch_node
        self._progress.subtasks = restored.subtasks
        self._ctx.nodes.update(restored.nodes)
        done = len(self._completed)
        published = len(self._progress.completed_chunks)
        click.echo(
            f'[resume] run {run_id}: {done} stage(s) already '
            f'complete, {published} chunk(s) published'
            + (
                ' — plan of record restored'
                if self._progress.plan_of_record
                else ''
            )
        )
        self._disposal.dispose_stale()
        if self._final_gate is not None:
            # A finished plan is built on as saved, not planned again,
            # so its approval on GitHub is checked again first.
            confirm_resumed(
                self._final_gate,
                resumed_plans(
                    self._ctx.config,
                    completed=self._completed,
                    published=self._progress.completed_chunks,
                ),
                approvals=self._plan.approvals,
                nodes=self._ctx.nodes,
            )

    def payload(self) -> dict:
        """
        Snapshot everything a run cannot rebuild from git.

        Sessions are recorded for ONE purpose: so a resume can dispose
        the VMs the previous attempt left running. Under --keep they
        accumulate for the whole run, which is exactly the leak a
        resume needs to clear, and undisposed handles ride along with
        them. See :mod:`sbx_omnigent.runner.state` for the rest.

        :returns: A JSON-serializable snapshot of the run.
        """
        return state.encode(
            state.RunState(
                run_id=self._ctx.run_id,
                pipeline=self._ctx.config.name,
                plan_of_record=self._progress.plan_of_record,
                subtasks=self._progress.subtasks,
                active_subtask=(
                    self._progress.module_id
                ),
                active_is_first=self._progress.active_is_first,
                completed=self._completed,
                sessions=list(self._registry.outstanding()),
                decisions=self._ledger.decisions,
                referrals=self._ledger.referrals,
                dispositions=self._triage.dispositions,
                blocking_claims=self._triage.blocking_claims,
                harness_versions=self._harness.recorded,
                completed_chunks=self._progress.completed_chunks,
                chunk_publishes=self._publisher.chunk_publishes,
                reviewed_ok=self._book.reviewed_ok,
                reviews=self._book.reviews,
                reader_turns=self._release.reader_turns,
                plan_history=self._plan.history,
                plan_approvals=self._plan.approvals,
                plan_settled=self._plan.settled,
                picks=self._book.picks,
                last_branch_node=self._progress.last_branch_node,
                published=self._publisher.published,
                nodes=self._ctx.nodes,
            )
        )

    def save(self) -> None:
        """
        Persist the run snapshot; never fail the run over it.

        Called as the run advances rather than at the end, so a crash
        leaves behind what has been achieved so far — most importantly
        the plan a human already sat through and approved.

        Locked: the payload walks the session list and the node map,
        and nodes of one stage now run at the same time, so an append
        from another node mid-walk would raise "changed size during
        iteration" — a crash in the one routine whose whole job is to
        make a crash survivable.
        """
        with self._ctx.lock:
            self._ctx.worktrees.write_run_state(
                self._ctx.run_id, self.payload()
            )
