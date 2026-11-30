"""Provision-only runs: every node stood up, and no turn driven.

A pipeline run without a task provisions each node's worktree and
session and keeps the microVMs up, so a human or a coordinator can
drive the topology by hand.
"""

from __future__ import annotations

from sbx_omnigent import pipeline
from sbx_omnigent.runner.context import RunContext
from sbx_omnigent.runner.forfeits import Forfeits
from sbx_omnigent.runner.lineage import review_target, seed_from
from sbx_omnigent.runner.records.results import NodeResult, RunResult
from sbx_omnigent.runner.session_disposal import SessionDisposal
from sbx_omnigent.runner.session_driver import SessionDriver
from sbx_omnigent.runner.stage_kinds import stage_kind


class Provisioner:
    """
    Stand every node up without driving it.

    :param ctx: The run.
    :param driver: Creates each node's session.
    :param forfeits: Which candidates a judge compares.
    :param disposal: Tears a partial provisioning down.
    :param resume: Whether this is a ``--resume``, whose worktrees
        replace the ones an earlier attempt left.

    :ivar bindings: One entry per session, naming its node, agent,
        session, worktree and mount mode.
    """

    def __init__(
        self,
        ctx: RunContext,
        *,
        driver: SessionDriver,
        forfeits: Forfeits,
        disposal: SessionDisposal,
        resume: bool,
    ) -> None:
        self.ctx = ctx
        self._driver = driver
        self._forfeits = forfeits
        self._disposal = disposal
        self._resume = resume
        self.bindings: list[dict[str, str]] = []

    def run(self) -> RunResult:
        """
        Provision every node's worktree + session; keep the VMs up.

        Drives no turns and commits nothing — it stands the topology up
        so a human/coordinator can drive it. Branch handoffs (``from``/
        ``needs`` inheritance) are seeded at provision time, so an
        un-driven upstream seeds from the base; drive top-to-bottom.

        :returns: A ``'provisioned'`` :class:`RunResult` with
            :attr:`RunResult.bindings`.
        :raises Exception: Re-raised after tearing down a partial
            provisioning.
        """
        try:
            for stage in self.ctx.config.stages:
                self._stage(stage)
        except Exception:
            self._disposal.teardown(preserve_run=True)
            raise
        return RunResult(
            run_id=self.ctx.run_id,
            status='provisioned',
            nodes=dict(self.ctx.nodes),
            bindings=list(self.bindings),
        )

    def _stage(self, stage: pipeline.PipelineStage) -> None:
        """
        Provision one stage, each of a parallel stage's in turn.

        :param stage: The stage.
        """
        if stage.parallel:
            for sub in stage.parallel:
                self._stage(sub)
            return
        kind = stage_kind(stage)
        if kind == 'writer':
            self._node(stage, 'writer', 'rw')
        elif kind == 'reader':
            self._node(stage, 'reader', 'ro')
        elif kind == 'check':
            self._node(stage, 'check', 'ro')
        elif kind == 'scan':
            # A scan runs on a fresh clone of what ships, cut when the
            # scan runs; there is nothing to stand up in advance.
            return
        elif kind == 'review':
            self._review(stage)
        else:  # judge
            self._judge(stage)

    def _node(
        self, stage: pipeline.PipelineStage, kind: str, mode: str
    ) -> None:
        """
        Provision a node that has its own clone.

        :param stage: The stage.
        :param kind: Its node kind.
        :param mode: ``'rw'`` for a writer, ``'ro'`` otherwise.
        """
        agent = stage.run[0]
        wt = self.ctx.worktrees.create_node_worktree(
            self.ctx.run_id, stage.id,
            from_node=seed_from(stage, self.ctx.nodes),
            replace=self._resume,
        )
        session = self._driver.create(agent, wt, mode, stage.id)
        branch = (
            self.ctx.worktrees.node_branch(self.ctx.run_id, stage.id)
            if kind == 'writer'
            else None
        )
        self.ctx.nodes[stage.id] = NodeResult(
            stage.id, kind, branch=branch, worktree=wt, session=session
        )
        self._bind(stage.id, agent, session, wt, mode)

    def _review(self, stage: pipeline.PipelineStage) -> None:
        """
        Provision a reviewer per agent, on the reviewed writer's clone.

        :param stage: The review stage.
        """
        target_wt = self.ctx.nodes[
            review_target(stage, self.ctx.nodes)
        ].worktree
        assert target_wt is not None
        for reviewer in stage.run:
            label = f'{stage.id}-{reviewer}'
            session = self._driver.create(reviewer, target_wt, 'ro', label)
            self._bind(label, reviewer, session, target_wt, 'ro')
        self.ctx.nodes[stage.id] = NodeResult(stage.id, 'review')

    def _judge(self, stage: pipeline.PipelineStage) -> None:
        """
        Provision a judge on a clone holding its candidates.

        :param stage: The judge stage.
        """
        candidates = self._forfeits.judge_candidates(stage)
        if not candidates:
            return
        wt = self.ctx.worktrees.create_judge_worktree(
            self.ctx.run_id, stage.id, candidates, replace=self._resume,
        )
        session = self._driver.create(stage.run[0], wt, 'ro', stage.id)
        self.ctx.nodes[stage.id] = NodeResult(
            stage.id, 'judge', worktree=wt, session=session
        )
        self._bind(stage.id, stage.run[0], session, wt, 'ro')

    def _bind(
        self, node: str, agent: str, session: str, worktree: str, mode: str
    ) -> None:
        """
        Record one session for the provision result.

        :param node: The node, or ``<review>-<reviewer>``.
        :param agent: The agent it runs.
        :param session: Its session.
        :param worktree: Its mount.
        :param mode: ``'rw'`` or ``'ro'``.
        """
        self.bindings.append({
            'node': node,
            'agent': agent,
            'session': session,
            'worktree': worktree,
            'mode': mode,
        })
