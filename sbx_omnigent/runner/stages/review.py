"""The review stage: reviewers vote on a writer's branch, by round.

Each round reads a snapshot of the branch, so a writer still working
cannot change the tree under its reviewers. The reviewers run side by
side, each in its own read-only VM that is freed the moment it votes. A
blocked round sends the blockers' findings back to the writer; a round
that did not conclude is run again; the stage's budget bounds both.
"""

from __future__ import annotations

import contextlib
import functools
import threading
import time
from collections.abc import Callable

import click

from sbx_omnigent import pipeline
from sbx_omnigent.runner.context import RunContext
from sbx_omnigent.runner.disputes import Disputes
from sbx_omnigent.runner.errors import PipelineRunError, _Blocked
from sbx_omnigent.runner.limits import (
    _LAUNCH_ATTEMPTS,
    _MAX_SILENT_REVIEW_ROUNDS,
    _REVIEW_RETRY_BACKOFF_S,
    _REVIEW_TURN_ATTEMPTS,
)
from sbx_omnigent.runner.lineage import review_target
from sbx_omnigent.runner.parsing.text import _excerpt, _printable
from sbx_omnigent.runner.parsing.verdicts import _UNVERIFIED, _review_done
from sbx_omnigent.runner.records.results import NodeResult
from sbx_omnigent.runner.render.pr_body import environment_by_stage
from sbx_omnigent.runner.review_book import ReviewBook
from sbx_omnigent.runner.review_turns import ReviewTurns
from sbx_omnigent.runner.review_verdicts import ReviewVerdicts
from sbx_omnigent.runner.session_disposal import SessionDisposal
from sbx_omnigent.runner.session_driver import SessionDriver
from sbx_omnigent.runner.stages.writer import WriterStage
from sbx_omnigent.swarm_session import (
    SwarmRunnerUnavailable,
    SwarmSessionError,
)

#: Runs named callables side by side and waits for all of them; see
#: ``PipelineRunner._parallel``.
Parallel = Callable[[str, list[tuple[str, Callable[[], None]]]], None]


class ReviewStage:
    """
    Run review stages.

    :param ctx: The run.
    :param book: Records each vote and keeps the stage's budget.
    :param driver: Creates each reviewer's session and drives its turn.
    :param disposal: Frees each reviewer's VM once it votes.
    :param verdicts: Resolves each reviewer's verdict.
    :param turns: What each reviewer is told.
    :param disputes: Stops a stage whose reviewers disputed the
        contract.
    :param writer: Commits late writes before a round, and is re-driven
        with the blockers' findings.
    :param node_slots: Caps the microVMs driven at once across the run.
    :param parallel: Runs a round's reviewers side by side.
    """

    def __init__(
        self,
        ctx: RunContext,
        *,
        book: ReviewBook,
        driver: SessionDriver,
        disposal: SessionDisposal,
        verdicts: ReviewVerdicts,
        turns: ReviewTurns,
        disputes: Disputes,
        writer: WriterStage,
        node_slots: threading.Semaphore,
        parallel: Parallel,
    ) -> None:
        self.ctx = ctx
        self._book = book
        self._driver = driver
        self._disposal = disposal
        self._verdicts = verdicts
        self._turns = turns
        self._disputes = disputes
        self._writer = writer
        self._node_slots = node_slots
        self._parallel = parallel

    def _turn(
        self,
        stage: pipeline.PipelineStage,
        reviewer: str,
        target_wt: str,
        round_no: int,
        outputs: dict[str, str],
        verdicts: dict[str, str | None],
        created: list[str],
    ) -> None:
        """
        One reviewer's whole turn: boot, review, vote, hand the VM back.

        Extracted so a stage's reviewers can run at the same time (see
        ``PipelineRunner._parallel``). They never needed ordering — each
        mounts the same branch read-only and votes independently — and
        running them in series made an increment wait through six
        reviewer turns end to end.

        *outputs* and *verdicts* are written under this reviewer's own
        key and read only once every reviewer has finished, so they
        need no lock of their own.

        :param stage: The review stage.
        :param reviewer: The reviewing agent's name.
        :param target_wt: The reviewed branch's worktree (mounted ro).
        :param round_no: Recorded review round.
        :param outputs: Per-reviewer report text, filled in place.
        :param verdicts: Per-reviewer verdict, filled in place.
        :param created: Collects this reviewer's session so the stage
            frees exactly its own guests. Unlike *outputs*, this IS
            shared with reviewers running concurrently, so it is
            appended under the lock.
        """
        # A reviewer drives its own turn, so it is what the cap counts.
        # Held boot to disposal: a reviewer is freed the moment it
        # votes, so its slot and its guest end together. Blocks rather
        # than failing — a stage declaring more reviewers than the host
        # can hold should run them in waves, not refuse to run.
        with self._node_slots:
            self._guest(stage, reviewer, target_wt, round_no,
                               outputs, verdicts, created)

    def _drive(
        self,
        stage: pipeline.PipelineStage,
        reviewer: str,
        target_wt: str,
        label: str,
        created: list[str],
    ) -> tuple[str, str]:
        """
        Boot a reviewer and drive its turn, retrying once if it dies.

        A reviewer is the safe thing to retry and the one that keeps
        killing campaigns. Its mount is READ-ONLY, it wrote nothing, and
        no verdict was recorded — so a second attempt costs a turn and
        nothing else. It is also much cheaper than the first: the build
        cache is warm from the attempt that just died.

        Retried on ANY failure rather than only on a diagnosed one. The
        two live cases both reported `failed: None`, which is precisely
        the state where classification is impossible — and the cost of
        guessing wrong is one turn, against a whole campaign for not
        retrying. See :data:`_REVIEW_TURN_ATTEMPTS`.

        A guest that never started a runner ran no turn at all, so it
        is retried against its own allowance, :data:`_LAUNCH_ATTEMPTS`,
        and leaves the turn retry for a turn that actually ran.

        :param stage: The review stage.
        :param reviewer: The reviewing agent's name.
        :param target_wt: The reviewed branch's worktree (mounted ro).
        :param label: The node label used in logs.
        :param created: Collects every session booted here, so the stage
            frees the abandoned one too.
        :returns: ``(session, reply)`` for the attempt that succeeded.
        :raises PipelineRunError: If the last attempt also fails.
        :raises SwarmRunnerUnavailable: If every launch failed.
        """
        attempt = launches = 0
        while True:
            session = self._driver.create(reviewer, target_wt, 'ro', label)
            # Recorded the moment it exists, not once the turn succeeds,
            # so a reviewer that dies mid-review still hands its
            # guest to the stage backstop instead of leaking it.
            with self.ctx.lock:
                created.append(session)
            try:
                return session, self._driver.drive(
                    session, self._turns.instruction(stage),
                    done=_review_done,
                )
            except SwarmRunnerUnavailable as exc:
                # No turn ran, so this spends a launch, not an attempt.
                launches += 1
                if launches == _LAUNCH_ATTEMPTS:
                    raise
                click.echo(
                    f'[review] {label}: its VM never started a runner '
                    f'(launch {launches} of {_LAUNCH_ATTEMPTS}: {exc}) — '
                    f'waiting {_REVIEW_RETRY_BACKOFF_S:.0f}s, then '
                    f'booting a fresh guest.'
                )
            except (PipelineRunError, SwarmSessionError) as exc:
                # SwarmSessionError as well as PipelineRunError: a turn
                # that never CAME BACK is as safe to retry as one that
                # came back failed, and every word of this method's
                # rationale covers it — read-only mount, nothing
                # written, no verdict recorded. It was escaping because
                # the two live in disjoint hierarchies, so the stage
                # died on the first dropped stream or server hiccup.
                attempt += 1
                if attempt == _REVIEW_TURN_ATTEMPTS:
                    raise
                click.echo(
                    f'[review] {label}: attempt {attempt} died '
                    f'({exc}); its mount was read-only and it recorded '
                    f'no verdict, so nothing is lost — waiting '
                    f'{_REVIEW_RETRY_BACKOFF_S:.0f}s, then booting a '
                    f'fresh guest and reviewing again.'
                )
            self._disposal.free(
                session, f'{label}: freeing the guest that died.'
            )
            # AFTER the guest is freed, so an outage is not waited out
            # while a dead VM holds its slot.
            time.sleep(_REVIEW_RETRY_BACKOFF_S)

    def _guest(
        self,
        stage: pipeline.PipelineStage,
        reviewer: str,
        target_wt: str,
        round_no: int,
        outputs: dict[str, str],
        verdicts: dict[str, str | None],
        created: list[str],
    ) -> None:
        """The turn itself, once a guest slot is in hand."""
        label = f'{stage.id}-{reviewer}'
        session, out = self._drive(
            stage, reviewer, target_wt, label, created
        )
        verdict, text = self._verdicts.resolve(session, out, label)
        outputs[reviewer] = text
        verdicts[reviewer] = verdict
        # BEFORE the disposal below: disposing a session deletes its
        # transcript, so this is the last moment the report exists
        # anywhere.
        self._book.record_review(
            stage.id, reviewer, round_no, verdict, session, text
        )
        # As soon as it votes, not once the stage ends. A reviewer that
        # has voted is holding a full guest away from one still
        # working, and reviewers are told to EXECUTE what they review,
        # so the others need that memory. Observed live while reviewers
        # still ran in series: one voted APPROVED and its idle 6 GB
        # guest stayed up for 1h50m while the remaining reviewer's
        # build thrashed at load 18 with every linker at 0% CPU.
        self._disposal.free(
            session,
            f'{label}: voted — freeing its microVM now so the '
            f'reviewers still working are not starved.',
        )

    def run(self, stage: pipeline.PipelineStage) -> None:
        """
        Review a writer's branch until its reviewers approve it.

        A blocked round re-drives the writer with the blockers' findings
        and reviews again, within the stage's budget. A round in which
        nobody blocked but some reviewer did not conclude is reviewed
        again on fresh VMs rather than re-driving the writer.

        :param stage: The review stage.
        :raises _Blocked: When the budget is spent, nothing can be
            re-driven, or the reviewers never conclude.
        :raises PipelineRunError: If a reviewer disputed the contract,
            or a round could not snapshot its branch.
        """
        target = review_target(stage, self.ctx.nodes)
        # The budget is charged to the STAGE, not to this call: a
        # gate failure re-enters here, and held in a local the count
        # started over while the recorded number kept climbing.
        #
        # The RECORDED number still comes from the records instead
        # (`ReviewBook.next_round`). Deriving it from the budget
        # labelled every re-review "round 1" — six of them on one
        # branch, which reads as six independent first rounds rather
        # than one block and the re-reviews that followed — and
        # collided the run-dir filenames, so each re-review overwrote
        # the last.
        inconclusive_rounds = 0
        while True:
            outputs: dict[str, str] = {}
            verdicts: dict[str, str | None] = {}
            round_no = self._book.next_round(stage.id)
            created: list[str] = []
            # Both per ROUND, not once per stage. A blocked round
            # re-drives the writer, so round two must read what that
            # fix turn produced — and a native-terminal writer can
            # still be writing when this round starts.
            self._writer.reconcile_late_writes(target)
            target_wt = self._snapshot(
                stage.id, target, round_no
            )
            try:
                self._parallel(
                    stage.id,
                    [
                        (
                            f'{stage.id}-{reviewer}',
                            # partial binds every argument NOW. A
                            # closure would capture the enclosing retry
                            # loop's variables by reference and read
                            # whatever the NEXT round rebound them to.
                            functools.partial(
                                self._turn, stage, reviewer,
                                target_wt, round_no, outputs, verdicts,
                                created,
                            ),
                        )
                        for reviewer in stage.run
                    ],
                )
            finally:
                # Backstop: anything the per-reviewer release could not
                # free (a delete that failed) is retried here. BY NAME,
                # not by an index mark — review-a and review-b run
                # concurrently, and a mark taken by one slices away the
                # other's live guests.
                #
                # Before the snapshot goes: those guests have it
                # mounted. In a `finally` so a turn that raises frees
                # both rather than leaking a guest AND a clone.
                self._disposal.dispose(created)
                self._dispose_snapshot(stage.id, round_no)
            self._note_environment_limits(stage.id, round_no)
            # A reviewer that never stated a verdict did not vote
            # AGAINST the branch — it failed to review. Those are
            # different failures with different remedies, and
            # conflating them is expensive: the writer gets re-driven
            # over a branch nobody objected to, and is handed the
            # reviewer's own narration in place of findings. Observed
            # live, a coder replied "there is no actionable finding to
            # address — it names no defect, file, line, or assertion"
            # and was right.
            blocking = [r for r, v in verdicts.items() if v == 'BLOCKING']
            silent = [r for r, v in verdicts.items() if v is None]
            # The environment stopped these, not the code. Like
            # silence, it is no finding the writer can act on: live, a
            # coder handed "cargo is unavailable" changed a deferred
            # item instead, and the next round found a defect in it.
            unverified = [
                r for r, v in verdicts.items() if v == _UNVERIFIED
            ]
            if not blocking and not silent and not unverified:
                self.ctx.nodes[stage.id] = NodeResult(
                    stage.id, 'review', verdict='APPROVED'
                )
                # Every reviewer of this branch installed a toolchain
                # and ran the suite against it. Remember that, so a
                # downstream judge is not sent to re-derive it.
                self._book.reviewed_ok.add(target)
                return
            if not blocking:
                # Nobody objected; the review simply did not conclude.
                # Retry the REVIEWERS, not the writer.
                inconclusive_rounds += 1
                if inconclusive_rounds <= _MAX_SILENT_REVIEW_ROUNDS:
                    why = '; '.join(
                        part for part in (
                            f'{", ".join(silent)} stated no verdict'
                            if silent else '',
                            f'{", ".join(unverified)} could not verify '
                            f'(the environment, not the code)'
                            if unverified else '',
                        ) if part
                    )
                    click.echo(
                        f'[review] {stage.id}: {why}, and nobody blocked '
                        f'— re-running the review on fresh VMs rather '
                        f'than re-driving {stage.on_block or "the writer"} '
                        f'over findings that do not exist '
                        f'({inconclusive_rounds}/'
                        f'{_MAX_SILENT_REVIEW_ROUNDS}).'
                    )
                    continue
                if unverified:
                    reasons = '\n'.join(
                        f'  {r}: {_excerpt(outputs.get(r, ""))}'
                        for r in unverified
                    )
                    click.echo(
                        f'[review] {stage.id}: {", ".join(unverified)} '
                        f'could not verify the branch, across '
                        f'{_MAX_SILENT_REVIEW_ROUNDS + 1} attempts: the '
                        f'environment stopped the build or the tests, '
                        f'and no defect was found. Blocking the run — the '
                        f'writer cannot fix the sandbox. Fix the '
                        f'environment (toolchain, image, egress) and '
                        f'--resume. What stopped them:\n{reasons}'
                    )
                # Out of retries. Silence is still BLOCKING — the
                # safe default is intact — but it blocks the RUN. It
                # must never re-drive the writer, because there is
                # nothing to hand it: relaying narration that names no
                # defect, file, line or assertion is precisely the harm
                # this separation exists to stop.
                if silent:
                    click.echo(
                        f'[review] {stage.id}: {", ".join(silent)} never '
                        f'stated a verdict, across '
                        f'{_MAX_SILENT_REVIEW_ROUNDS + 1} attempts. '
                        f'Blocking — a review that did not conclude is '
                        f'not a finding anyone can act on. Their reports '
                        f'are in the run directory.'
                    )
                self.ctx.nodes[stage.id] = NodeResult(
                    stage.id, 'review', verdict='BLOCKING'
                )
                raise _Blocked(
                    stage.id, self._book.rounds_spent(stage.id) + 1
                )
            self._disputes.halt_on_review(stage, outputs, blocking)
            rounds = self._book.spend_round(stage.id)
            if rounds > self.ctx.max_rounds or not stage.on_block:
                self.ctx.nodes[stage.id] = NodeResult(
                    stage.id, 'review', verdict='BLOCKING'
                )
                raise _Blocked(stage.id, rounds)
            # ONLY explicit blockers supply findings.
            findings = '\n\n'.join(
                f'[{r}]\n{outputs[r]}' for r in blocking
            )
            self._writer.redrive(stage.on_block, findings)

    def _note_environment_limits(self, stage_id: str, round_no: int) -> None:
        """
        Say what the sandbox stopped this round's reviewers running.

        Only what is NEW to the stage: an item an earlier round already
        reported is not repeated, so each is said once per stage (#41).
        Derived from the records, so a resumed run does not repeat
        what it said before stopping.

        :param stage_id: The review stage whose round just voted.
        :param round_no: That round.
        """
        with self.ctx.lock:
            records = [r for r in self._book.reviews if r.stage == stage_id]
        earlier = {
            text
            for rec in records
            if rec.round_no < round_no
            for text in rec.environment
        }
        fresh = [
            (text, who)
            for _stage, items in environment_by_stage(
                [r for r in records if r.round_no == round_no]
            )
            for text, who in items
            if text not in earlier
        ]
        if not fresh:
            return
        listed = '\n'.join(
            f'  - {_printable(text)} [{", ".join(who)}]'
            for text, who in fresh
        )
        click.echo(
            f'[environment] {stage_id}: the sandbox stopped '
            f'{len(fresh)} supplementary check(s). They were not run, '
            f'and are not filed as findings:\n{listed}'
        )

    @staticmethod
    def _snapshot_label(stage_id: str, round_no: int) -> str:
        """
        The snapshot directory name for one review round.

        Keyed on the STAGE, not the reviewed node: two review stages
        can target one writer, and a stage id is unique by
        construction while a target is not.
        """
        return f'{stage_id}-r{round_no}'

    def _snapshot(
        self, stage_id: str, target: str, round_no: int
    ) -> str:
        """
        Cut the tree this review round reads, at the branch tip.

        Raises rather than falling back to the writer's live clone: the
        fallback is the behaviour this exists to remove, and taking it
        silently would leave a round racing a writer with nothing in
        the log to say so.

        :param stage_id: The review stage (names the snapshot).
        :param target: The writer node under review.
        :param round_no: The recorded review round.
        :returns: The snapshot path, mounted ``:ro`` by every reviewer.
        :raises PipelineRunError: If the snapshot cannot be cut.
        """
        label = self._snapshot_label(stage_id, round_no)
        try:
            return self.ctx.worktrees.create_review_snapshot(
                self.ctx.run_id, target, label=label
            )
        except click.ClickException as exc:
            raise PipelineRunError(
                f'could not snapshot {target!r} for review round '
                f'{round_no}: {exc}. Reviewers read a snapshot of the '
                f'branch so a writer still working cannot change the '
                f'tree under them, and the judge reads the same '
                f'commit — so this is not something to work around by '
                f'reading the live worktree.'
            ) from exc

    def _dispose_snapshot(
        self, stage_id: str, round_no: int
    ) -> None:
        """
        Remove a round's snapshot once its reviewers have voted.

        Best-effort: a clone that will not delete must never fail a
        review that decided cleanly. It is source-only, and a resume
        replaces it by name.

        :param stage_id: The review stage that named the snapshot.
        :param round_no: The recorded review round.
        """
        label = self._snapshot_label(stage_id, round_no)
        with contextlib.suppress(click.ClickException):
            self.ctx.worktrees.dispose_node_worktrees(self.ctx.run_id, [label])
