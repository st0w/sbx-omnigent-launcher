"""Freeing a microVM as soon as nothing can drive it again.

A finished stage's session used to live until its chunk published. For
a stage nothing will drive again, that holds a full guest through the
heaviest part of the module for nothing. This frees each such session
when its stage completes, and frees writers pre-warmed during planning
that a chunked plan will never use.
"""

from __future__ import annotations

import contextlib

import click

from sbx_omnigent.pipeline.model import PipelineStage
from sbx_omnigent.runner.context import RunContext
from sbx_omnigent.runner.idle_writers import IdleWriters
from sbx_omnigent.runner.progress import RunProgress
from sbx_omnigent.runner.session_disposal import SessionDisposal
from sbx_omnigent.runner.session_registry import SessionRegistry
from sbx_omnigent.runner.stage_kinds import writer_is_terminal
from sbx_omnigent.runner.stages.writer import WriterStage
from sbx_omnigent.swarm_session import SwarmSessionError


class SessionRelease:
    """
    Free finished sessions, and the pre-warmed writers left unused.

    :param ctx: The run.
    :param progress: The chunk being built, which prefixes its node
        ids.
    :param registry: The sessions already released.
    :param disposal: Frees a session and its microVM.
    :param writer: Lands a writer's late work, and holds the pre-warmed
        writers.
    :param idle: Told of each writer kept up for a re-drive, which it
        may free when another VM waits long for room.
    :param keep: ``--keep``: free nothing, for inspection.
    """

    def __init__(
        self,
        ctx: RunContext,
        *,
        progress: RunProgress,
        registry: SessionRegistry,
        disposal: SessionDisposal,
        writer: WriterStage,
        idle: IdleWriters,
        keep: bool,
    ) -> None:
        self.ctx = ctx
        self._progress = progress
        self._registry = registry
        self._disposal = disposal
        self._writer = writer
        self._idle = idle
        self._keep = keep
        #: node id -> its transcript, captured just before the session
        #: was freed. Disposing DELETES a session, so a reader whose
        #: conversation is committed later (the planner) must have it
        #: read out first. Saved with the run state, and replaced from
        #: it on a resume.
        self.reader_turns: dict[str, tuple[tuple[str, str], ...]] = {}

    def after_stage(self, stage: PipelineStage, kind: str) -> None:
        """
        Free a finished reader's or judge's microVM straight away.

        Sessions used to live until the CHUNK published, which for a
        reader or a judge is pure waste: neither is ever driven again.
        Every turn on one is driven inside its own stage, and the
        two loop-back paths — a blocking review and a failed
        verification gate — resolve only to WRITERS. So a judge that
        finished picking sat on a full guest through the refactor, the
        final review and the verification gate: the heaviest part of
        the module, and exactly when the memory is wanted.

        That is not a rounding error. Observed live on a 17 GB host: a
        completed judge held 6 GB while the refactor's linker was being
        OOM-killed, and the gate — the single heaviest job in the run —
        was about to ask for 8 GB more.

        A writer is released only when nothing can drive it again —
        see :meth:`_writer_never_re_driven`. One that a review gate or
        the verification gate can loop back to keeps its session, so
        the fix turn inherits the review context.

        Best-effort. A delete that fails leaves the session tracked, so
        teardown and the next ``--resume`` still try again.

        :param stage: The stage that just completed.
        :param kind: Its :func:`stage_kind`.
        """
        # A verifier and a contract check belong with the reader and
        # the judge: each is driven once, inside its own stage, and
        # nothing loops back to it. Left out of this tuple either would
        # hold a full guest through publish — the exact waste described
        # above.
        if self._keep or kind not in (
            'reader', 'judge', 'writer', 'verify', 'check'
        ):
            return
        if kind == 'writer':
            if not self._writer_never_re_driven(stage):
                self._idle.keep(stage.id)
                return
            # Freeing the VM ends the agent's writes, and a
            # native-terminal writer keeps working past its own settle.
            # Land whatever arrived late before the guest goes.
            self._writer.reconcile_late_writes(stage.id)
        node = self.ctx.nodes.get(stage.id)
        session = node.session if node is not None else None
        if session is None or session in self._registry.released:
            return
        if kind == 'reader':
            self._keep_transcript(stage.id, session)
        self._disposal.free(
            session,
            f'{stage.id}: freed its microVM — a {kind} is never '
            f're-driven, and holding it costs a full guest for the '
            f'rest of the module.',
        )

    def dispose_prewarmed(self) -> None:
        """
        Tear down writers pre-warmed during planning (campaign).

        A campaign's nodes are named ``<chunk>-<stage>``, so it can use
        none of these. Each VM goes through
        :meth:`SessionDisposal.free`, so teardown does not dispose it a
        second time, and the clones are removed now rather than left on
        disk until the run ends (#31). ``--keep`` keeps both.
        """
        prewarmed = sorted(self._writer.prewarmed)
        for node_id in prewarmed:
            node = self.ctx.nodes.pop(node_id, None)
            if node and node.session:
                self._disposal.free(
                    node.session,
                    f'{node_id}: pre-warmed, but the plan chunked, so a '
                    f'per-chunk writer replaces it.',
                )
        self._writer.prewarmed.clear()
        if self._keep or not prewarmed:
            return
        # Reclaiming disk must never fail a healthy run.
        with contextlib.suppress(click.ClickException):
            self.ctx.worktrees.dispose_node_worktrees(
                self.ctx.run_id, prewarmed
            )

    def _keep_transcript(self, stage_id: str, session: str) -> None:
        """
        Read a reader's conversation out before its session is deleted.

        The planner's whole conversation is committed beside its plan
        at publish, and disposing DELETES the session — so read it out
        here or that record dies with the VM.

        :param stage_id: The reader's stage.
        :param session: Its session, about to be freed.
        """
        try:
            turns = self.ctx.sessions.read_transcript(session)
        except SwarmSessionError:
            turns = []
        if turns:
            self.reader_turns[stage_id] = tuple(turns)
            return
        # THE moment the record is lost. Everything downstream reads an
        # empty buffer and skips in silence, so say it here, while the
        # session that held it still exists.
        click.echo(
            f'[plan-record] {stage_id}: its transcript read back EMPTY, '
            f'so there is nothing to buffer. The design conversation '
            f'dies with this VM.'
        )

    def _writer_never_re_driven(
        self, stage: PipelineStage
    ) -> bool:
        """
        Whether nothing left in the pipeline can drive this writer.

        Delegates to :func:`writer_is_terminal` so the release and the
        disk estimate cannot drift apart — the estimate exists to model
        what the runner actually does, and the last time one changed
        without the other it demanded 14 GB that no longer got used.

        :param stage: The writer stage that just completed, whose id
            carries the chunk prefix in a campaign.
        :returns: Whether it is safe to free its microVM.
        """
        stage_id = stage.id
        sub = self._progress.active_subtask
        if sub is not None and stage_id.startswith(f'{sub.id}-'):
            stage_id = stage_id[len(sub.id) + 1 :]
        return writer_is_terminal(self.ctx.config, stage_id)
