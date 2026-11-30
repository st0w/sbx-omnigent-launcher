"""The plan gate: nothing is built until the plan is approved.

The planner asks its questions in its session and a human answers them
there. Once the plan is approved, the planner writes it as one
document in one more turn, and every ``checks:`` stage naming the plan
checks it before it is final (#49).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable

import click

from sbx_omnigent import pipeline
from sbx_omnigent.runner.captures import TurnCapture
from sbx_omnigent.runner.context import RunContext
from sbx_omnigent.runner.parallel import Parallel
from sbx_omnigent.runner.parsing.plans import (
    _PLAN_REPLY_TAIL,
    select_plan_of_record,
)
from sbx_omnigent.runner.plan_approval.source import ApprovalSource
from sbx_omnigent.runner.progress import RunProgress
from sbx_omnigent.runner.prompts.checks import (
    _APPROVED_AS_IS,
    _PLAN_DECISION_PHRASES,
)
from sbx_omnigent.runner.prompts.plans import consolidation_instruction
from sbx_omnigent.runner.session_driver import SessionDriver
from sbx_omnigent.runner.stages.check import CheckStage
from sbx_omnigent.swarm_session import SwarmSessionError


class PlanApproval:
    """
    Hold the run at the plan until it is approved, then check it.

    :param ctx: The run.
    :param progress: The module being planned, which scopes the
        consolidation turn.
    :param driver: Drives the consolidation and dispute turns.
    :param capture: Keeps the planning conversation when the wait for
        approval is lost.
    :param checks: Finds and runs the checks naming a plan.
    :param source: Where the approval comes from.
    :param parallel: Runs the checks naming one plan side by side.
    :param complete: Marks stages complete, so the DAG does not run a
        plan check again after its plan stage.
    """

    def __init__(
        self,
        ctx: RunContext,
        *,
        progress: RunProgress,
        driver: SessionDriver,
        capture: TurnCapture,
        checks: CheckStage,
        source: ApprovalSource,
        parallel: Parallel,
        complete: Callable[[Iterable[str]], None],
    ) -> None:
        self.ctx = ctx
        self._progress = progress
        self._driver = driver
        self._capture = capture
        self._checks = checks
        self._source = source
        self._parallel = parallel
        self._complete = complete

    def await_approval(
        self, session: str, first_reply: str, stage: pipeline.PipelineStage
    ) -> str:
        """
        Block the pipeline until a human approves the plan in the UI.

        The planner asks its questions; a human answers them directly in
        the Omnigent plan session and replies ``APPROVED`` once the plan
        is complete. After approval, the planner is driven ONE more turn
        to emit a clean, consolidated FINAL plan (the back-and-forth
        leaves the last message reading like a chat reply); that becomes
        the plan of record shared downstream and committed to the repo.

        The consolidation reply is captured from the SETTLED session,
        not the turn's streamed reply: a conversational agy planner is
        still replying to the human's APPROVED when the turn fires, and
        its reply lags — trusting the streamed reply captures that prior
        message. So it waits for the session to settle around the turn
        and reads the final assistant message. Falls back to the
        approval text, then the first reply, if nothing was captured.

        When a ``checks:`` stage names this plan (#49), every approval
        is followed by that check, before the plan is final. A dispute
        goes back to this session and approval reopens: the human
        settles it with the planner, and approves again, which
        re-consolidates and re-checks. :data:`_APPROVED_AS_IS` accepts
        the plan over the last check's disputes without another check.

        :param session: The planner session.
        :param first_reply: The planner's first reply, used last.
        :param stage: The plan stage, to find the checks that name it.
        :returns: The plan of record.
        :raises KeyboardInterrupt: On Ctrl-C while waiting.
        :raises SwarmSessionError: When the planner session is gone.
        """
        sessions = self.ctx.sessions
        checks = self._checks.plan_checks(stage)
        click.echo(
            f'[plan] Planner is awaiting your review in the Omnigent UI '
            f'(session {session}). Answer its questions there, then send '
            f'a message whose ENTIRE text is "APPROVED" — a turn that '
            f'says anything else will not release the gate, deliberately. '
            f'The pipeline is blocked until you do.'
            + (
                f' The plan is then checked by '
                f'{", ".join(c.id for c in checks)} before it is final.'
                if checks else ''
            )
        )
        names = ', '.join(c.id for c in checks)
        sessions.post_notice(
            session,
            'Your move: reply exactly APPROVED when the plan is right',
            'Ask questions or ask for changes in normal messages first. '
            'When the plan is right, send a message that is exactly: '
            'APPROVED\n\nNothing else may be in that message, or it does '
            'not count. The planner then writes the final plan'
            + (
                f', and {names} checks it: a command for each claim the '
                f'plan makes about existing code. That takes a few '
                f'minutes.'
                if checks
                else ', and the pipeline moves on.'
            ),
        )
        disputes: list[tuple[str, str]] = []
        while True:
            approved, phrase = self._wait(session, checks)
            sessions.post_notice(
                session,
                'Approved: the planner is writing the final plan',
                'The planner is consolidating the final plan from this '
                'conversation (one more turn).',
            )
            plan = self._consolidate(session, approved, first_reply)
            if not checks:
                sessions.post_notice(
                    session, 'The plan is final: the pipeline moves on'
                )
                return plan
            if disputes and phrase == _APPROVED_AS_IS:
                click.echo(
                    f'[plan] {stage.id}: accepted AS IS over the '
                    f'disputes the last check raised, without another '
                    f'check. The disputed round is in the reviews record.'
                )
                sessions.post_notice(
                    session,
                    'Accepted as is: the plan is final',
                    f'Accepted over {len(disputes)} problem(s) from the '
                    f'last check, without another check. The pipeline '
                    f'moves on.',
                )
                return plan
            sessions.post_notice(
                session,
                'Checking the plan (a few minutes): nothing to do yet',
                f'{names}: running a command for each claim the plan '
                f'makes about existing code, and reading its sections '
                f'against each other. The result appears here when it '
                f'finishes.',
            )
            disputes = self.check(stage, plan)
            if not disputes:
                click.echo(
                    f'[plan] {stage.id}: the plan check found no false '
                    f'claim or contradiction; the plan is final.'
                )
                sessions.post_notice(
                    session,
                    'Plan check passed: the plan is final',
                    f'{names} found no false claim and no contradiction. '
                    f'The pipeline moves on.',
                )
                return plan
            self._report_disputes(session, stage, disputes)

    def check(
        self, stage: pipeline.PipelineStage, plan: str
    ) -> list[tuple[str, str]]:
        """
        Run every check that names this plan, side by side.

        Each check stage is marked complete here, so the DAG does not
        run it again after the plan stage.

        :param stage: The plan stage.
        :param plan: The plan to check.
        :returns: ``(check id, claim)`` per dispute, check by check.
        """
        checks = self._checks.plan_checks(stage)
        found: dict[str, tuple[str, ...]] = {}

        def run(check: pipeline.PipelineStage) -> None:
            found[check.id] = self._checks.run_plan_check(check, plan)

        self._parallel(
            f'{stage.id}-checks',
            [(check.id, lambda check=check: run(check)) for check in checks],
        )
        with self.ctx.lock:
            self._complete(check.id for check in checks)
        return [
            (check.id, claim)
            for check in checks
            for claim in found.get(check.id, ())
        ]

    def _wait(
        self, session: str, checks: list[pipeline.PipelineStage]
    ) -> tuple[str, str]:
        """
        Wait for the human's approval, capturing the session on loss.

        :param session: The planner session.
        :param checks: The checks naming this plan; with any, the
            override phrase is accepted too.
        :returns: ``(approved plan text, phrase sent)``.
        :raises KeyboardInterrupt: On Ctrl-C while waiting.
        :raises SwarmSessionError: When the planner session is gone.
        """
        phrases = _PLAN_DECISION_PHRASES if checks else ('APPROVED',)
        try:
            decision = self._source.wait(session, phrases)
            approved = decision.plan
            click.echo(
                f'[plan] approval received from the session '
                f'({len(approved or "")} chars of approved plan); '
                f'consolidating.'
            )
        except KeyboardInterrupt:
            # The expensive one. A human sits in this conversation for
            # tens of minutes, and the plan reaches the run state only
            # once the stage COMPLETES — so interrupting here destroys
            # every question, answer and draft with the session.
            self._capture.turn(
                session, 'interrupted (Ctrl-C) awaiting plan approval'
            )
            raise
        except SwarmSessionError:
            # The same loss through a different door: the wait has no
            # time limit, so it ends this way only when the planner
            # session is gone. Whatever the server still holds of it is
            # captured, as on Ctrl-C.
            self._capture.turn(
                session, 'the planner session went away awaiting plan '
                'approval'
            )
            raise
        return approved, decision.phrase

    def _consolidate(
        self, session: str, approved: str, first_reply: str
    ) -> str:
        """
        Drive the consolidation turn and choose the plan of record.

        :param session: The planner session.
        :param approved: The plan text the human approved.
        :param first_reply: The planner's first reply, used last.
        :returns: The consolidated plan.
        """
        sessions = self.ctx.sessions
        # Let the planner's reply to APPROVED settle so the
        # consolidation turn doesn't race it, drive the turn, then let
        # THAT settle and read the final message (agy's reply lags).
        sessions.wait_for_session_idle(session)
        self._driver.drive(
            session, consolidation_instruction(self._progress.active_subtask)
        )
        sessions.wait_for_session_idle(session)
        consolidated = sessions.read_latest_reply(session)
        # Never trust the consolidation reply blind: a planner that has
        # already written the plan may just acknowledge the approval.
        plan = select_plan_of_record(
            consolidated,
            sessions.read_assistant_replies(session, tail=_PLAN_REPLY_TAIL),
            approved,
        )
        if plan is not None and plan is not consolidated:
            click.echo(
                f'[plan] the consolidation turn returned only a short '
                f'reply ({len(consolidated or "")} chars); recovered the '
                f'full plan ({len(plan)} chars) from the session.'
            )
        return plan or approved or first_reply

    def _report_disputes(
        self,
        session: str,
        stage: pipeline.PipelineStage,
        disputes: list[tuple[str, str]],
    ) -> None:
        """
        Put a plan check's disputes before the human, in their session.

        Sent as one turn to the planner, so the planner can walk the
        human through each and propose a correction. The checker does
        not negotiate with the planner, and nothing is changed without
        the human: approval reopens, and their next reply decides.

        :param session: The planner session.
        :param stage: The plan stage.
        :param disputes: ``(check id, claim)`` per dispute.
        """
        sessions = self.ctx.sessions
        reports = '\n\n'.join(
            f'--- {check_id} ---\n{self.ctx.nodes[check_id].output}'
            for check_id in dict.fromkeys(cid for cid, _c in disputes)
        )
        sessions.post_notice(
            session,
            f'Plan check found {len(disputes)} problem(s): the planner '
            f'will propose fixes',
            'The report from the check follows, sent to the planner, '
            'which will walk you through each problem.',
        )
        self._driver.drive(
            session,
            f'From the pipeline, not the human: a read-only check of the '
            f'plan you just consolidated found {len(disputes)} problem(s): '
            f'a claim about the existing code that the repository '
            f'contradicts, or two sections that contradict each other. It '
            f'ran commands against the repository; its reports are '
            f'below.\n\n{reports}\n\nWalk the human through each problem '
            f'and propose what you would change, and wait for them. Do not '
            f'output a final plan yet. When they reply APPROVED, the plan '
            f'is consolidated and checked again; if they reply '
            f'{_APPROVED_AS_IS}, it is accepted as it stands.',
        )
        sessions.post_notice(
            session,
            'Your move: reply APPROVED to re-check, or APPROVED AS IS to '
            'accept',
            'Settle the problems above with the planner, in normal '
            'messages. Then send a message that is exactly one of:\n\n'
            'APPROVED: the planner writes the final plan again, and it is '
            'checked again.\n\nAPPROVED AS IS: the plan is accepted as it '
            'stands, with no further check.',
        )
        listed = '\n'.join(f'  [{cid}] {claim}' for cid, claim in disputes)
        click.echo(
            f'[plan] {stage.id}: the plan check found {len(disputes)} '
            f'problem(s):\n{listed}\nThey are in the planning session '
            f'with the full reports. Settle them there, then reply '
            f'APPROVED (consolidated and checked again) or '
            f'{_APPROVED_AS_IS} (accepted without another check).'
        )
