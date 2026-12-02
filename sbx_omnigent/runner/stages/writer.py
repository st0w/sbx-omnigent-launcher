"""The writer stage: a writer's turn, driven to a committed branch.

A writer is provisioned on its own clone, seeded from the branch it
inherits, and may be booted early while the human is still planning.
Its turn is retried once on a fresh VM when it was lost, salvaged as a
commit when it failed, and asked once to finish when it did not say it
had. A writer is driven again with findings from a review, a scan, the
verification gate or a writer rule, and every turn ends in a commit
attributed to the node.
"""

from __future__ import annotations

import time

import click

from sbx_omnigent.pipeline.model import PipelineStage, _iter_stages
from sbx_omnigent.runner.captures import TurnCapture
from sbx_omnigent.runner.context import RunContext
from sbx_omnigent.runner.disputes import Disputes
from sbx_omnigent.runner.errors import PipelineRunError
from sbx_omnigent.runner.failure_notes import lost_not_failed
from sbx_omnigent.runner.idle_writers import IdleWriters
from sbx_omnigent.runner.limits import (
    _LAUNCH_ATTEMPTS,
    _WRITER_RETRY_BACKOFF_S,
    _WRITER_TURN_ATTEMPTS,
)
from sbx_omnigent.runner.lineage import seed_from
from sbx_omnigent.runner.parsing.verdicts import (
    _writer_done,
    parse_disputes,
    work_finished,
)
from sbx_omnigent.runner.progress import RunProgress
from sbx_omnigent.runner.prompts.writer import (
    _WORK_COMPLETE,
    _WRITER_FINISH,
    _WRITER_FINISH_ASK,
)
from sbx_omnigent.runner.records.results import NodeResult
from sbx_omnigent.runner.review_book import ReviewBook
from sbx_omnigent.runner.session_disposal import SessionDisposal
from sbx_omnigent.runner.session_driver import SessionDriver
from sbx_omnigent.runner.stage_kinds import stage_kind
from sbx_omnigent.runner.writer_policy import WriterPolicy
from sbx_omnigent.runner.writer_turns import WriterTurns
from sbx_omnigent.swarm_session import (
    SwarmRunnerUnavailable,
    SwarmSessionError,
)


class WriterStage:
    """
    Run writer stages, and drive a writer again with findings.

    :param ctx: The run.
    :param progress: The run's progress: the writer as the last node
        that produced a branch.
    :param book: Forgets that a branch cleared review once it changes.
    :param driver: Creates the writer's session and drives its turns.
    :param disposal: Frees the VM of a lost turn before a retry.
    :param capture: Keeps the turns worth reading later.
    :param disputes: Stops a writer that disputed its contract.
    :param policy: The writer rules checked after each turn.
    :param turns: What the writer is told.
    :param idle: Keeps a writer from being freed while it is driven
        again.
    :param resume: Whether this is a ``--resume``, whose clones replace
        the ones an earlier attempt left.
    """

    def __init__(
        self,
        ctx: RunContext,
        *,
        progress: RunProgress,
        book: ReviewBook,
        driver: SessionDriver,
        disposal: SessionDisposal,
        capture: TurnCapture,
        disputes: Disputes,
        policy: WriterPolicy,
        turns: WriterTurns,
        idle: IdleWriters,
        resume: bool,
    ) -> None:
        self.ctx = ctx
        self._progress = progress
        self._book = book
        self._driver = driver
        self._disposal = disposal
        self._capture = capture
        self._disputes = disputes
        self._policy = policy
        self._turns = turns
        self._idle = idle
        self._resume = resume
        #: Node ids pre-warmed during planning, disposed at campaign
        #: start: their un-namespaced VMs are replaced per chunk.
        self.prewarmed: set[str] = set()

    def provision(
        self, stage: PipelineStage
    ) -> NodeResult:
        """
        Create a writer node's worktree + session, WITHOUT driving it.

        Shared by the normal writer path and pre-warming: it stands up
        the clone (seeded from the upstream branch as it stands now) and
        boots + warms the microVM. The node's turn is driven later.

        :param stage: The writer stage to provision.
        :returns: The recorded (un-driven) :class:`NodeResult`.
        """
        agent = stage.run[0]
        self._require_seed(stage)
        wt = self.ctx.worktrees.create_node_worktree(
            self.ctx.run_id, stage.id,
            from_node=seed_from(stage, self.ctx.nodes),
            replace=self._resume,
        )
        session = self._driver.create(agent, wt, 'rw', stage.id)
        node = NodeResult(
            stage.id,
            'writer',
            branch=self.ctx.worktrees.node_branch(self.ctx.run_id, stage.id),
            worktree=wt,
            session=session,
        )
        self.ctx.nodes[stage.id] = node
        return node

    def prewarm(self) -> None:
        """
        Boot every writer node's VM now, during the planning wait.

        Called once the interactive planner is awaiting human approval:
        each writer's microVM boots and its TUI warms while the human is
        still planning, so the moment the plan is approved the swarm is
        ready to drive rather than cold-start node by node. Writers
        are provisioned in stage order, so an upstream's branch exists
        before a downstream one seeds ``from`` it (the downstream clone
        starts at the upstream's base and is reseeded onto the real tip
        at drive time — see :meth:`run`). Judge/review nodes are
        NOT pre-warmed: they are gated on the writers finishing.

        A writer is pre-warmed ONLY when its seed branch already exists.
        Cutting a clone needs ``origin/pl/<run>/<seed>`` to be a real
        commit, and a writer seeded from a JUDGE (e.g. a refactor pass
        over the winner) has no such branch until that judge runs and
        aliases it — pre-warming it fails the whole run with "not a
        commit". Those writers are simply left to provision lazily at
        drive time, by which point the branch exists.
        """
        for stage in _iter_stages(self.ctx.config.stages):
            if (
                stage_kind(stage) != 'writer'
                or stage.id in self.ctx.nodes
            ):
                continue
            seed = seed_from(stage, self.ctx.nodes)
            if seed is not None and not self._has_branch(seed):
                continue
            self.provision(stage)
            self.prewarmed.add(stage.id)

    def _has_branch(self, node_id: str) -> bool:
        """Whether *node_id* has a hub branch yet to clone from."""
        node = self.ctx.nodes.get(node_id)
        return bool(node and node.branch)

    def run(self, stage: PipelineStage) -> None:
        """
        Drive a writer stage to a committed branch.

        :param stage: The writer stage.
        :raises PipelineRunError: If the writer never finished, disputed
            its contract, or broke a writer rule it could not be
            re-driven out of.
        """
        node = self.ctx.nodes.get(stage.id)
        if node is None or node.session is None:
            node = self.provision(stage)
        else:
            # Pre-warmed during planning: the clone was seeded from the
            # upstream's BASE (the upstream had not committed yet), so
            # reseed onto its now-committed tip before driving.
            seed = seed_from(stage, self.ctx.nodes)
            if seed is not None:
                self.ctx.worktrees.reseed_node_worktree(
                    self.ctx.run_id, stage.id, seed
                )
        self._drive(stage, node)
        # A native-TUI writer (agy) keeps writing files after its turn
        # reports idle; wait for the worktree to settle so the commit
        # captures the finished tree, not an empty/partial one.
        self.ctx.worktrees.wait_for_node_settle(self.ctx.run_id, stage.id)
        assert node.session is not None
        self._halt_on_unfinished(stage.id, node.session, node.output)
        self.commit(stage.id, f'{stage.id}: implement')
        # Before the gates below: both answer a problem by re-driving,
        # and a writer cannot re-drive its way out of a contract it
        # cannot satisfy.
        self._disputes.halt_on_writer(stage)
        self._policy.enforce(stage)
        self._progress.last_branch_node = stage.id

    def _drive(
        self, stage: PipelineStage, node: NodeResult
    ) -> None:
        """
        Drive a writer's turn, retrying once if the turn was lost.

        A failed turn is salvaged every time: the agent may already
        have written real work into the worktree, and a timeout can
        land AFTER most of a stage is done. Committing it puts that
        work on the node's branch, where it is durable and a resume
        picks it up, instead of dying with the worktree.

        A LOST turn is then retried on a fresh VM mounting the same
        worktree, which already holds the salvaged commit (see
        :data:`_WRITER_TURN_ATTEMPTS` for what counts as lost). The
        VM that lost it is freed first, and when it cannot be freed
        (``--keep``, or a failed dispose) there is no retry: two agents
        would be writing into one tree.

        :param stage: The writer stage.
        :param node: Its node, carrying a live session.
        :raises PipelineRunError: If the turn failed and was not lost,
            or the last attempt failed too.
        :raises SwarmSessionError: Likewise, for a turn that never came
            back.
        """
        attempt = launches = 0
        while True:
            assert node.session is not None
            try:
                node.output = self._finish(
                    stage.id,
                    node.session,
                    self._driver.drive(
                        node.session,
                        self._turns.first(stage) + _WRITER_FINISH,
                        done=_writer_done,
                    ),
                )
                return
            except (PipelineRunError, SwarmSessionError) as exc:
                # SwarmSessionError too: a turn timeout raises it, and
                # salvaging only PipelineRunError lost exactly the work
                # the salvage exists for.
                self._commit_partial(stage.id)
                # A VM that never started a runner ran no turn, so it
                # spends a launch, not the lost-turn retry.
                never_started = isinstance(exc, SwarmRunnerUnavailable)
                if never_started:
                    launches += 1
                    exhausted = launches == _LAUNCH_ATTEMPTS
                else:
                    attempt += 1
                    exhausted = (
                        attempt == _WRITER_TURN_ATTEMPTS
                        or not lost_not_failed(exc)
                    )
                if exhausted or not self._disposal.free(
                    node.session,
                    f'{stage.id}: freeing the VM that lost its turn.',
                ):
                    raise
                what = (
                    f'its VM never started a runner (launch {launches} '
                    f'of {_LAUNCH_ATTEMPTS})' if never_started
                    else f'attempt {attempt} was lost'
                )
                click.echo(
                    f'[retry] {stage.id}: {what} ({exc}); its work is '
                    f'committed to the node branch, so waiting '
                    f'{_WRITER_RETRY_BACKOFF_S:.0f}s, then booting a '
                    f'fresh VM on the same worktree.'
                )
                # AFTER the guest is freed, so an outage is not waited
                # out while a dead VM holds its room on the VM budget.
                time.sleep(_WRITER_RETRY_BACKOFF_S)
                assert node.worktree is not None
                node.session = self._driver.create(
                    stage.run[0], node.worktree, 'rw', stage.id
                )

    def _finish(
        self, stage_id: str, session: str, out: str
    ) -> str:
        """
        Ask a writer once more when it neither disputed nor finished.

        A dispute is never asked again: it stops the run either way.
        Only a reply with neither is sent :data:`_WRITER_FINISH_ASK`,
        and its answer replaces the reply.

        :param stage_id: The writer stage's id.
        :param session: Its session, still alive.
        :param out: Its reply.
        :returns: The reply to act on: *out*, or the answer to the ask.
        """
        if parse_disputes(out) or work_finished(out):
            return out
        click.echo(
            f'[writer] {stage_id}: its reply did not end with '
            f'{_WORK_COMPLETE}, so it has not finished; asking it once to '
            f'finish before anything is committed.'
        )
        return self._driver.drive(
            session, _WRITER_FINISH_ASK, done=_writer_done
        )

    def _halt_on_unfinished(
        self, stage_id: str, session: str, out: str
    ) -> None:
        """
        Stop when a writer never said it finished, keeping its work.

        A reply reaching here was already asked once to finish. Without
        :data:`_WORK_COMPLETE` the tree may still be mid-change, and a
        review or the gate would spend its rounds on it. The tree is
        committed as partial work and the stage is not recorded as
        complete, so ``--resume`` runs it again from that commit.

        :param stage_id: The writer stage's id.
        :param session: Its session, still alive, to capture.
        :param out: Its reply after the one ask to finish.
        :raises PipelineRunError: When the reply never said it finished.
        """
        if parse_disputes(out) or work_finished(out):
            return
        self._capture.turn(session, 'did not finish its turn')
        self._commit_partial(stage_id)
        raise PipelineRunError(
            f'{stage_id}: the writer did not finish its turn. Neither its '
            f'reply nor the one it was asked for ends with a line reading '
            f'{_WORK_COMPLETE}, so the tree may still be mid-change. It '
            f'is committed as partial work, and the run stops rather than '
            f'review it. Its turn is in the run directory under turns/; '
            f'--resume runs the stage again from that commit.'
        )

    def _commit_partial(self, node_id: str) -> None:
        """
        Commit whatever a failed writer left behind; never raise.

        Best-effort by construction: this runs while an error is already
        propagating, so it must not mask that error with one of its own.
        A clean worktree simply commits nothing.

        :param node_id: The writer whose tree to preserve, and the
            author the commit is attributed to — see :meth:`commit` for
            why the agent's name must not appear here.
        """
        try:
            committed = self.ctx.worktrees.commit_node(
                self.ctx.run_id,
                node_id,
                message=f'{node_id}: partial work (turn did not complete)',
                author=f'{node_id} <{node_id}@pipeline.local>',
            )
        except click.ClickException:
            return
        if committed:
            click.echo(
                f'[salvage] {node_id}: the turn failed, but its work was '
                f'committed to the node branch — a resume continues from '
                f'it rather than redoing the stage.'
            )

    def _ensure_session(
        self, stage: PipelineStage
    ) -> None:
        """
        Give a restored writer a live session before driving it again.

        A node restored on RESUME deliberately carries no session — the
        VM it named belongs to a process that has exited. Nor does a
        writer whose idle VM was freed so another VM could have its
        room (see :mod:`sbx_omnigent.runner.idle_writers`). But its
        worktree and its committed branch survive, so a review that
        blocks on it (or the verification gate) must still be able to
        loop back. Attach a NEW session to the EXISTING worktree rather
        than re-provisioning: re-cutting the clone would discard exactly
        the work being looped back over.

        Without this, the first blocking review after a resume died on a
        bare ``AssertionError`` — the run's own state having correctly
        refused to record a dead handle.

        :param stage: The writer stage about to be re-driven.
        """
        node = self.ctx.nodes[stage.id]
        if node.session is not None or node.worktree is None:
            return
        click.echo(
            f'[session] {stage.id}: booting a new session on its '
            f'existing worktree so the loop-back can run.'
        )
        node.session = self._driver.create(
            stage.run[0], node.worktree, 'rw', stage.id
        )

    def redrive(
        self,
        stage_id: str,
        findings: str,
        *,
        message: str | None = None,
        instruction: str | None = None,
    ) -> None:
        """
        Hand a writer findings to fix, and commit what it does.

        :param stage_id: The writer stage to drive again.
        :param findings: What it must fix, for the fix turn.
        :param message: The commit message, if not the default.
        :param instruction: A turn the caller wrote, sent as is instead
            of the fix turn.
        :raises PipelineRunError: If the writer never finished its turn.
        """
        # Held from the session check to the commit: a run waiting for
        # room may free idle writers, and must not free this one.
        with self._idle.driving(stage_id):
            self._redrive(
                stage_id, findings, message=message, instruction=instruction
            )

    def _redrive(
        self,
        stage_id: str,
        findings: str,
        *,
        message: str | None,
        instruction: str | None,
    ) -> None:
        """
        :meth:`redrive`, once the writer is held from being freed.

        :param stage_id: The writer stage to drive again.
        :param findings: What it must fix, for the fix turn.
        :param message: The commit message, if not the default.
        :param instruction: A turn the caller wrote, or ``None``.
        :raises PipelineRunError: If the writer never finished its turn.
        """
        stage = self.ctx.stage_by_id[stage_id]
        node = self.ctx.nodes[stage_id]
        # The branch is about to change, so "every reviewer ran the
        # suite against this" stops being true. Harmless while it lived
        # only in memory for one stage; now that it is persisted and
        # survives a resume, a stale entry would tell a later judge not
        # to check a branch nobody has checked since.
        self._book.reviewed_ok.discard(stage_id)
        self._ensure_session(stage)
        assert node.session is not None
        # A writer's own contract rides on its fix turn; see
        # WriterTurns.fix. A turn the caller wrote stands as written.
        turn = (
            instruction if instruction is not None
            else self._turns.fix(stage, findings)
        )
        node.output = self._finish(
            stage_id, node.session,
            self._driver.drive(
                node.session, turn + _WRITER_FINISH, done=_writer_done
            ),
        )
        # Kept even on success: this session is disposed at publish, and
        # what a writer did with a reviewer's findings is exactly what
        # someone reading the pull request later wants to see.
        self._capture.turn(node.session, 'loop-back fix turn')
        self.ctx.worktrees.wait_for_node_settle(self.ctx.run_id, stage_id)
        self._halt_on_unfinished(stage_id, node.session, node.output)
        self.commit(
            stage_id, message or f'{stage_id}: address review'
        )

    def _branch_producing_needs(
        self, stage: PipelineStage
    ) -> list[str]:
        """
        The stages *stage* declares a need on that produce a branch.

        Read from the DECLARED pipeline, not from the nodes that have
        run: the bug this serves is precisely a node being absent, so
        asking the run what exists answers the wrong question.

        :param stage: The stage whose needs to classify.
        :returns: Ids of needed writer/judge stages, in declared order.
        """
        return [
            need
            for need in stage.needs
            if (needed := self.ctx.stage_by_id.get(need)) is not None
            and stage_kind(needed) in ('writer', 'judge')
        ]

    def _require_seed(self, stage: PipelineStage) -> None:
        """
        Refuse to cut a writer that has lost the branch it inherits.

        ``seed_from`` returns ``None`` for two different situations:
        this writer legitimately starts from the base branch, and the
        writer it inherits from is missing. They are indistinguishable
        to the caller, and the second silently substitutes
        ``base_branch`` — which for a competing implementation means
        building with none of the frozen tests its rival is held to.
        The judge then compares work done under two contracts and
        reports it as a choice.

        There is no case where cutting a competing implementation from
        an unfrozen base is what was wanted, so this refuses instead.

        :param stage: The writer stage about to be provisioned.
        :raises PipelineRunError: When a needed writer/judge branch
            cannot be resolved.
        """
        if seed_from(stage, self.ctx.nodes) is not None:
            return
        missing = self._branch_producing_needs(stage)
        if not missing:
            return
        raise PipelineRunError(
            f'writer {stage.id!r} inherits from '
            f'{", ".join(repr(n) for n in missing)}, and no branch for '
            f'it can be resolved. Cutting from the base branch instead '
            f'would build this stage without anything its upstream '
            f'produced — for a competing writer, without the frozen '
            f'tests its rival is held to — so the run stops here. A '
            f'resume whose state lost that node is the usual cause.'
        )


    def commit(self, node_id: str, message: str) -> None:
        """
        Commit a node's work, attributed to the NODE.

        Attributed to the node (``impl-a``) and never to the agent that
        happened to run it (``impl_claude``), because the judge and the
        reviewers can read this. Each judge candidate is a standalone
        clone with a real ``.git`` directory — deliberately, so git
        works inside the VM — so one ``git log`` in ``./impl-a`` printed
        the model family straight out of the author field, and the
        reviewers see the same through their ``:ro`` node mount. A judge
        that can tell which family wrote which candidate is not making
        the blind comparison the two-writer race assumes.

        The agent name is not a parameter at all, rather than a
        parameter callers are trusted to pass neutrally: the only way to
        keep this closed is to make the leak unexpressible. It is also
        simply more accurate — the node is what the branch is named for.

        :param node_id: The node whose worktree to commit.
        :param message: The commit message.
        """
        self.ctx.worktrees.commit_node(
            self.ctx.run_id,
            node_id,
            message=message,
            author=f'{node_id} <{node_id}@pipeline.local>',
        )

    def reconcile_late_writes(self, node_id: str) -> None:
        """
        Commit work that landed after a writer's stage finished.

        A native-terminal writer keeps working after its turn reports
        done AND after the settle-and-commit fires. Observed live: a
        writer committed a 31-line manifest at 23:58 and wrote the
        1080-line implementation at 00:26 — twenty-eight minutes later
        — leaving its branch a stub that a human had to fix by hand. No
        grace at commit time can cover a gap like that, so the branch
        is reconciled with the worktree at the moment it starts to
        matter: before reviewers read it.

        That placement is deliberate. Reviewers mount the WORKTREE
        ``:ro`` while the judge clones the BRANCH, so a divergence
        means the two disagree about what a candidate even is — one
        spends half an hour on code the other will never see.
        Reconciling here makes them agree.

        Best-effort throughout: a reconcile that cannot run must never
        fail a review that would otherwise proceed.

        :param node_id: The writer node about to be reviewed.
        """
        node = self.ctx.nodes.get(node_id)
        stage = self.ctx.stage_by_id.get(node_id)
        if node is None or node.kind != 'writer' or stage is None:
            return
        try:
            dirty = self.ctx.worktrees.node_is_dirty(self.ctx.run_id, node_id)
            # An agent that ran `git commit` itself leaves a CLEAN
            # tree that the hub has never seen. Asking only about
            # dirtiness read that as nothing to do, so the work
            # reached no reviewer, no judge and no publish.
            ahead = self.ctx.worktrees.node_ahead_of_hub(
                self.ctx.run_id, node_id
            )
            if not dirty and not ahead:
                return
            click.echo(
                f'[commit] {node_id}: '
                + (
                    'work landed after its stage finished'
                    if dirty
                    else 'the agent committed inside its VM and the '
                         'branch never saw it'
                )
                + ' — settling and committing it so the branch matches '
                'what the reviewers will read.'
            )
            if dirty:
                self.ctx.worktrees.wait_for_node_settle(
                    self.ctx.run_id, node_id
                )
            self.commit(node_id, f'{node_id}: late write')
        except click.ClickException as exc:
            click.echo(f'[commit] {node_id}: could not reconcile: {exc}')
