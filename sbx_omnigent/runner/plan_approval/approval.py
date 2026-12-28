"""The plan gate: nothing is built until the plan is approved.

The planner asks its questions in its session and a human answers them
there. What the human approves becomes a numbered version of the plan
(see :mod:`~sbx_omnigent.runner.plan_approval.versions`), and every
``checks:`` stage naming the plan checks it before it is final (#49).

An approval of a complete plan is that plan, kept exactly as written.
Only an approval of a conversational message, such as a change
proposal, has the planner write the whole plan out, and that rewrite is
shown to the human, with what changed, and waits for its own approval
before anything checks it. Until 2026-11-30 every approval was followed
by a rewrite that nobody saw, and that was what got checked and built.
"""

from __future__ import annotations

import functools
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass

import click

from sbx_omnigent.pipeline.model import PipelineStage
from sbx_omnigent.runner.captures import TurnCapture
from sbx_omnigent.runner.context import RunContext
from sbx_omnigent.runner.parallel import Parallel
from sbx_omnigent.runner.parsing.plans import (
    _PLAN_REPLY_TAIL,
    plan_shape_failures,
    select_plan_of_record,
)
from sbx_omnigent.runner.paths import chunk_plan_path
from sbx_omnigent.runner.plan_approval import notices
from sbx_omnigent.runner.plan_approval.approved import (
    ApprovedPlan,
    ChangesAsked,
)
from sbx_omnigent.runner.plan_approval.edits import (
    EditsRefused,
    apply_edits,
    parse_edits,
)
from sbx_omnigent.runner.plan_approval.restored import (
    Settled,
    SettledPlan,
    settled_version,
)
from sbx_omnigent.runner.plan_approval.source import (
    ApprovalSource,
    FinalGate,
)
from sbx_omnigent.runner.plan_approval.versions import (
    PlanVersion,
    PlanVersions,
    plan_diff,
    same_text,
)
from sbx_omnigent.runner.progress import RunProgress
from sbx_omnigent.runner.prompts.checks import (
    _APPROVED_AS_IS,
    _PLAN_DECISION_PHRASES,
)
from sbx_omnigent.runner.prompts.plans import (
    consolidation_instruction,
    dispute_instruction,
    edits_refused_instruction,
    github_changes_instruction,
)
from sbx_omnigent.runner.records.reviews import ReviewRecord
from sbx_omnigent.runner.session_driver import SessionDriver
from sbx_omnigent.runner.stages.check import CheckStage
from sbx_omnigent.swarm_session import SwarmSessionError


class PlanApproval:
    """
    Hold the run at the plan until it is approved, then check it.

    :param ctx: The run.
    :param progress: The module being planned, which scopes the
        rewrite turn.
    :param driver: Drives the rewrite and dispute turns.
    :param capture: Keeps the planning conversation when the wait for
        approval is lost.
    :param checks: Finds and runs the checks naming a plan.
    :param source: Where the approval comes from.
    :param parallel: Runs the checks naming one plan side by side.
    :param complete: Marks stages complete, so the DAG does not run a
        plan check again after its plan stage.
    :param save_state: Persists the run's state, so a settled plan
        survives a failure on its way to approval.
    :param reviews: The run's review records, whose check rounds can
        prove a plan settled for a resume.
    :param final_gate: Holds the final plan until it is approved
        somewhere an agent cannot approve it, such as GitHub; ``None``
        when the approval in the session is the last word.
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
        save_state: Callable[[], None],
        reviews: Callable[[], Sequence[ReviewRecord]],
        final_gate: FinalGate | None = None,
    ) -> None:
        self.ctx = ctx
        self._progress = progress
        self._driver = driver
        self._capture = capture
        self._checks = checks
        self._source = source
        self._parallel = parallel
        self._complete = complete
        self._save_state = save_state
        self._reviews = reviews
        self._final_gate = final_gate
        #: Each planner's accepted versions, oldest first, by its node.
        #: Kept in the run state, so the history committed at publish
        #: survives a resume (see :class:`RepoRecords`).
        self.history: dict[str, tuple[PlanVersion, ...]] = {}
        #: Where each plan's approval at the final gate is, by its
        #: planner's node. Kept in the run state, so the plan of
        #: record's commit can link it and a resume can check it again.
        self.approvals: dict[str, ApprovedPlan] = {}
        #: Which version of each plan was final, by its planner's node,
        #: until a request for changes reopens it. Kept in the run
        #: state, so a resume takes it to approval without planning
        #: again (see :mod:`~.restored`).
        self.settled: dict[str, SettledPlan] = {}

    def restored(self, stage: PipelineStage) -> Settled | None:
        """
        The version of *stage*'s plan an earlier attempt settled.

        :param stage: The plan stage, as its planner's node runs it.
        :returns: The version, or ``None`` when none is recorded and
            none can be proven.
        """
        return settled_version(
            self.history.get(stage.id, ()),
            self.settled.get(stage.id),
            checks=[check.id for check in self._checks.plan_checks(stage)],
            reviews=self._reviews(),
        )

    def await_approval(
        self,
        session: str,
        stage: PipelineStage,
        *,
        settled: Settled | None = None,
    ) -> str:
        """
        Block the pipeline until a human approves the plan in the UI.

        The planner asks its questions; a human answers them directly in
        the Omnigent plan session and replies ``APPROVED`` once the plan
        is complete. What they approved is the planner's last message:
        when that is a complete plan, it is the next version as it
        stands. When it is conversational (a change proposal, say), the
        planner writes the whole plan out once more, and that rewrite is
        shown with what changed and waits for an approval of its own.

        When a ``checks:`` stage names this plan (#49), every new
        version is checked before the plan is final, and the checker is
        told what changed since the version it checked last. A dispute
        goes back to this session and approval reopens: the human
        settles it with the planner, and approves again.
        :data:`_APPROVED_AS_IS` accepts the plan over the last check's
        disputes without another check.

        With a final gate, the plan settled here then waits for its
        approval there, and the disputes it was accepted over are
        shown with it. Changes asked there go to the planner, and the
        plan is settled here again, with its versions numbered on.

        On a resume, a version an earlier attempt settled goes straight
        to the final gate, and is not planned again.

        :param session: The planner session.
        :param stage: The plan stage, to find the checks that name it.
        :param settled: The version an earlier attempt settled, if any.
        :returns: The plan of record: the last version accepted.
        :raises KeyboardInterrupt: On Ctrl-C while waiting.
        :raises SwarmSessionError: When the planner session is gone.
        :raises PipelineRunError: When a rewrite holds no plan at all.
        :raises click.ClickException: When the final gate cannot put
            the plan up for approval.
        """
        versions = PlanVersions()
        if settled is not None:
            versions = PlanVersions.resumed(
                self.history.get(stage.id, ()), settled.version
            )
            self._say_restored(session, stage, settled)
        while True:
            if settled is None:
                version, accepted = self._settle(session, stage, versions)
            else:
                version, accepted = settled.version, list(settled.accepted)
                settled = None
            self._keep_settled(stage, version, accepted)
            asked = self._at_final_gate(session, stage, version, accepted)
            if asked is None:
                return version.text
            del self.settled[stage.id]
            # Changes were asked where the plan is approved: back to
            # the planner, with them, to settle as before.
            self._driver.drive(
                session,
                github_changes_instruction(
                    asked, version.number, version.text
                ),
            )

    def _keep_settled(
        self,
        stage: PipelineStage,
        version: PlanVersion,
        accepted: list[tuple[str, str]],
    ) -> None:
        """
        Record *version* as final, and save the state at once.

        Saved before the final gate, which can fail on its way: live, a
        push to GitHub was refused, and a plan already checked had to
        be planned again.

        :param stage: The plan stage.
        :param version: The version settled.
        :param accepted: The disputes it was accepted over.
        """
        self.settled[stage.id] = SettledPlan(
            number=version.number, accepted=tuple(accepted)
        )
        self._save_state()

    def _say_restored(
        self, session: str, stage: PipelineStage, settled: Settled
    ) -> None:
        """
        Tell the console and the session the plan was not planned again.

        :param session: The planner session.
        :param stage: The plan stage.
        :param settled: The version restored.
        """
        number = settled.version.number
        how = (
            'the run recorded it'
            if settled.proof == 'recorded'
            else 'its check passed this exact text'
        )
        click.echo(
            f'[plan] {stage.id}: version {number} was settled in an '
            f'earlier attempt ({how}); it goes to approval without '
            f'planning again.'
        )
        self.ctx.sessions.post_notice(
            session,
            f'Version {number} was settled in an earlier attempt',
            f'It is not planned again. {self._next_step(sentence=True)}',
        )

    def _at_final_gate(
        self,
        session: str,
        stage: PipelineStage,
        version: PlanVersion,
        accepted: list[tuple[str, str]],
    ) -> str | None:
        """
        Hold the settled plan at the final gate, if there is one.

        The plan is named by its planner's node, ``stage.id``: in a
        per-module campaign the stage is the module's namespaced copy,
        ``<module>-<stage>``, already. Adding the module's id again
        named it ``<module>-<module>-<stage>``, under which nothing
        looked it up: a resume refused the approved plan, and the plan
        of record's commit did not name its approval.

        :param session: The planner session.
        :param stage: The plan stage, as its planner's node ran it.
        :param version: The version settled in the session.
        :param accepted: The disputes it was accepted over.
        :returns: ``None`` once approved, or with no gate; otherwise
            the changes asked, for the planner.
        """
        if self._final_gate is None:
            return None
        module = self._progress.active_subtask
        key = stage.id
        answer = self._final_gate.approve(
            session,
            key,
            chunk_plan_path(self.ctx.config, module),
            version.text,
            accepted=[f'{check}: {claim}' for check, claim in accepted],
        )
        if isinstance(answer, ChangesAsked):
            return answer.text
        self.approvals[key] = answer
        return None

    def _settle(
        self, session: str, stage: PipelineStage, versions: PlanVersions
    ) -> tuple[PlanVersion, list[tuple[str, str]]]:
        """
        Settle the plan in its session: approvals, rewrites and checks.

        :param session: The planner session.
        :param stage: The plan stage.
        :param versions: The plan's versions so far: none at first, all
            of them when changes asked at the final gate reopen it.
        :returns: The last version accepted, and the disputes it was
            accepted over (none unless accepted as is).
        :raises KeyboardInterrupt: On Ctrl-C while waiting.
        :raises SwarmSessionError: When the planner session is gone.
        :raises PipelineRunError: When a rewrite holds no plan at all.
        """
        sessions = self.ctx.sessions
        checks = self._checks.plan_checks(stage)
        self._open(session, checks)
        names = ', '.join(c.id for c in checks)
        pending: _Rewrite | None = None
        disputes: list[tuple[str, str]] = []
        while True:
            approved, phrase = self._wait(session, checks)
            as_is = bool(disputes) and phrase == _APPROVED_AS_IS
            before = versions.latest
            try:
                version = _accept(versions, pending, approved, as_is=as_is)
            except EditsRefused as exc:
                pending = None
                self._refuse_edits(session, stage, before, exc.reasons)
                continue
            if version is None:
                pending = self._rewrite(session, stage, versions)
                continue
            pending = None
            self._announce(session, stage, versions, version, before)
            if not checks:
                sessions.post_notice(
                    session, f'The plan is final: {self._next_step()}'
                )
                return version, []
            if as_is:
                click.echo(
                    f'[plan] {stage.id}: accepted AS IS over the '
                    f'disputes the last check raised, without another '
                    f'check. The disputed round is in the reviews record.'
                )
                sessions.post_notice(
                    session,
                    'Accepted as is: the plan is final',
                    f'Version {version.number} is accepted over '
                    f'{len(disputes)} problem(s) from the last check, '
                    f'without another check. '
                    f'{self._next_step(sentence=True)}',
                )
                return version, disputes
            sessions.post_notice(
                session,
                'Checking the plan (a few minutes): nothing to do yet',
                f'{names}: running a command for each claim version '
                f'{version.number} makes about existing code, and reading '
                f'its sections against each other. The result appears '
                f'here when it finishes.',
            )
            disputes = self.check(
                stage, version.text, note=versions.check_note(version)
            )
            versions.checked(version)
            if not disputes:
                click.echo(
                    f'[plan] {stage.id}: the plan check found no false '
                    f'claim or contradiction in version '
                    f'{version.number}; the plan is final.'
                )
                sessions.post_notice(
                    session,
                    'Plan check passed: the plan is final',
                    f'{names} found no false claim and no contradiction '
                    f'in version {version.number}. '
                    f'{self._next_step(sentence=True)}',
                )
                return version, []
            self._report_disputes(session, stage, disputes, version)

    def _open(
        self, session: str, checks: list[PipelineStage]
    ) -> None:
        """
        Tell the human the plan waits for them, and how to approve it.

        :param session: The planner session.
        :param checks: The checks naming this plan.
        """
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
        self.ctx.sessions.post_notice(
            session,
            'Your move: reply exactly APPROVED when the plan is right',
            'Ask questions or ask for changes in normal messages first. '
            'When the plan is right, send a message that is exactly: '
            'APPROVED\n\nNothing else may be in that message, or it does '
            'not count. What you approve is the last message from the '
            'planner: '
            'when that is the whole plan, it is kept exactly as written. '
            'Otherwise the planner writes the plan out in full, and you '
            'approve that too'
            + (
                f'. Then {names} checks it: a command for each claim the '
                f'plan makes about existing code. That takes a few '
                f'minutes.'
                if checks
                else f', and then {self._next_step()}.'
            ),
        )

    def _next_step(self, *, sentence: bool = False) -> str:
        """
        What happens once the plan is final.

        :param sentence: Whether it stands as a sentence of its own.
        :returns: That, capitalised and ended when a sentence.
        """
        step = (
            'the pipeline moves on'
            if self._final_gate is None
            else 'approve it on GitHub to start the build'
        )
        return f'{step[0].upper()}{step[1:]}.' if sentence else step

    def _announce(
        self,
        session: str,
        stage: PipelineStage,
        versions: PlanVersions,
        version: PlanVersion,
        before: PlanVersion | None,
    ) -> None:
        """
        Show the human the version just accepted, and keep it.

        :param session: The planner session.
        :param stage: The plan stage.
        :param versions: The plan's versions.
        :param version: The version accepted.
        :param before: The newest version before this approval.
        """
        new = version is not before
        changes = versions.changes(version) if new else ''
        if new:
            self._save(stage, version.number, version.text, changes)
            self.history[stage.id] = versions.all()
        click.echo(
            f'[plan] {stage.id}: version {version.number} accepted '
            f'({len(version.text)} chars, '
            + (
                f'{version.source})'
                if new
                else 'unchanged)'
            )
        )
        headline, details = notices.accepted(version, changes, new=new)
        self.ctx.sessions.post_notice(session, headline, details)

    def _rewrite(
        self,
        session: str,
        stage: PipelineStage,
        versions: PlanVersions,
    ) -> _Rewrite | None:
        """
        Have the planner write the plan out, and show it for approval.

        Driven only when the human approved a conversational message.
        The reply is captured from the SETTLED session, not the turn's
        streamed reply: a conversational agy planner is still replying
        to the human's APPROVED when the turn fires, and its reply lags.

        :param session: The planner session.
        :param stage: The plan stage.
        :param versions: The plan's versions.
        :returns: The rewrite, waiting for the human's approval, or
            ``None`` when it is the newest version unchanged.
        :raises PipelineRunError: When no reply in the session is a
            plan.
        """
        sessions = self.ctx.sessions
        sessions.post_notice(
            session,
            'Approved: the planner is writing the plan out in full',
            'Your approval was of a message that is not the whole plan, '
            'so the planner is writing the plan out (one more turn). You '
            'approve that before anything checks it.',
        )
        sessions.wait_for_session_idle(session)
        self._driver.drive(
            session, consolidation_instruction(self._progress.active_subtask)
        )
        sessions.wait_for_session_idle(session)
        reply = sessions.read_latest_reply(session)
        # Never trust the reply blind: a planner that has already
        # written the plan may just acknowledge the approval.
        text = select_plan_of_record(
            reply, sessions.read_assistant_replies(
                session, tail=_PLAN_REPLY_TAIL
            ),
        )
        if text is not reply:
            click.echo(
                f'[plan] the rewrite turn returned only a short reply '
                f'({len(reply or "")} chars); recovered the full plan '
                f'({len(text)} chars) from the session.'
            )
        latest = versions.latest
        if latest is not None and same_text(latest.text, text):
            sessions.post_notice(session, *notices.unchanged(latest))
            return None
        number = latest.number + 1 if latest else 1
        changes = (
            plan_diff(
                latest,
                PlanVersion(number=number, text=text, source='rewritten'),
            )
            if latest else ''
        )
        saved = self._save(stage, number, text, changes)
        click.echo(
            f'[plan] {stage.id}: the rewrite ({len(text)} chars) waits for '
            f'approval as version {number}.'
        )
        sessions.post_notice(
            session, *notices.rewrite(number, text, changes, saved=saved)
        )
        return _Rewrite(text=text, reply=reply or '')

    def _save(
        self,
        stage: PipelineStage,
        number: int,
        text: str,
        changes: str,
    ) -> str:
        """
        Keep a version, and its diff, in the run folder.

        Best-effort, like every run-folder record.

        :param stage: The plan stage.
        :param number: The version's number.
        :param text: The plan.
        :param changes: Its diff from the version before, or ``''``.
        :returns: The plan's path in the run folder.
        """
        path = f'plans/{stage.id}/v{number}.md'
        worktrees = self.ctx.worktrees
        worktrees.write_run_artifact(self.ctx.run_id, path, text)
        if changes:
            worktrees.write_run_artifact(
                self.ctx.run_id, f'plans/{stage.id}/v{number}.diff', changes
            )
        return path

    def check(
        self, stage: PipelineStage, plan: str, *, note: str = ''
    ) -> list[tuple[str, str]]:
        """
        Run every check that names this plan, side by side.

        Each check stage is marked complete here, so the DAG does not
        run it again after the plan stage.

        :param stage: The plan stage.
        :param plan: The plan to check.
        :param note: Which version it is, and what changed since the
            version checked last.
        :returns: ``(check id, claim)`` per dispute, check by check.
        """
        checks = self._checks.plan_checks(stage)
        found: dict[str, tuple[str, ...]] = {}

        def run(check: PipelineStage) -> None:
            found[check.id] = self._checks.run_plan_check(
                check, plan, note=note
            )

        self._parallel(
            f'{stage.id}-checks',
            [(check.id, functools.partial(run, check)) for check in checks],
        )
        with self.ctx.lock:
            self._complete(check.id for check in checks)
        return [
            (check.id, claim)
            for check in checks
            for claim in found.get(check.id, ())
        ]

    def _wait(
        self, session: str, checks: list[PipelineStage]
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
                f'({len(approved or "")} chars approved).'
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

    def _report_disputes(
        self,
        session: str,
        stage: PipelineStage,
        disputes: list[tuple[str, str]],
        version: PlanVersion,
    ) -> None:
        """
        Put a plan check's disputes before the human, in their session.

        Sent as one turn to the planner, so the planner can walk the
        human through each and propose each fix as an exact edit to
        the version checked, which the turn carries. The checker does
        not negotiate with the planner, and nothing is changed without
        the human: approval reopens, and their next reply decides.

        :param session: The planner session.
        :param stage: The plan stage.
        :param disputes: ``(check id, claim)`` per dispute.
        :param version: The version that was checked.
        """
        sessions = self.ctx.sessions
        reports = '\n\n'.join(
            f'--- {check_id} ---\n{self.ctx.nodes[check_id].output}'
            for check_id in dict.fromkeys(cid for cid, _c in disputes)
        )
        sessions.post_notice(session, *notices.disputes_found(len(disputes)))
        self._driver.drive(
            session,
            dispute_instruction(
                len(disputes), reports, version.number, version.text
            ),
        )
        sessions.post_notice(session, *notices.your_move_after_disputes())
        listed = '\n'.join(f'  [{cid}] {claim}' for cid, claim in disputes)
        click.echo(
            f'[plan] {stage.id}: the plan check found {len(disputes)} '
            f'problem(s) in version {version.number}:\n{listed}\nThey are '
            f'in the planning session with the full reports. Settle them '
            f'there, then reply APPROVED (the agreed edits applied and '
            f'checked again) or {_APPROVED_AS_IS} (accepted without '
            f'another check).'
        )

    def _refuse_edits(
        self,
        session: str,
        stage: PipelineStage,
        version: PlanVersion | None,
        reasons: list[str],
    ) -> None:
        """
        Send approved edits that did not apply back to the planner.

        Nothing changes: the version stands, and approval reopens once
        the planner has posted the edits again.

        :param session: The planner session.
        :param stage: The plan stage.
        :param version: The version the edits were for.
        :param reasons: Why each refused edit did not apply.
        """
        assert version is not None  # edits are read only against one
        listed = '\n'.join(f'  {reason}' for reason in reasons)
        click.echo(
            f'[plan] {stage.id}: {len(reasons)} approved edit(s) did not '
            f'apply to version {version.number}; sent back to the '
            f'planner:\n{listed}'
        )
        self.ctx.sessions.post_notice(
            session, *notices.edits_refused(version, reasons)
        )
        self._driver.drive(
            session, edits_refused_instruction(version.number, reasons)
        )


@dataclass(frozen=True)
class _Rewrite:
    """
    A plan the planner wrote out, waiting for the human's approval.

    :param text: The plan.
    :param reply: The planner's reply to the rewrite turn. An approval
        of that reply approves *text*, which differs from it only when
        the plan had to be recovered from an earlier message.
    """

    text: str
    reply: str


def _accept(
    versions: PlanVersions,
    pending: _Rewrite | None,
    approved: str,
    *,
    as_is: bool,
) -> PlanVersion | None:
    """
    The version an approval accepts; ``None`` when it needs a rewrite.

    :param versions: The plan's versions.
    :param pending: A rewrite waiting for approval, if any.
    :param approved: The planner's last message before the approval.
    :param as_is: Whether the human accepted the plan over the last
        check's disputes.
    :returns: The version accepted, or ``None`` when *approved* is not
        a plan and there is no rewrite or checked version it accepts.
    :raises EditsRefused: When *approved* holds edits to the newest
        version that do not apply exactly.
    """
    if pending is not None and same_text(approved, pending.reply):
        return versions.add(pending.text, 'rewritten')
    latest = versions.latest
    if latest is not None:
        # Edits are read only against a version: before the first
        # one there is nothing to edit, and the message is treated as
        # any other that is not the whole plan.
        edits = parse_edits(approved)
        if edits:
            return versions.add(apply_edits(latest.text, edits), 'edited')
    if not plan_shape_failures(approved):
        return versions.add(approved, 'approved')
    if as_is and latest is not None:
        # "As it stands": the version just checked, never a rewrite
        # of it that nobody has seen.
        return latest
    return None
