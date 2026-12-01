"""The verify stage: a verifier checks findings before they are filed.

A ``verifies:`` stage reads every finding and blocking report this
module's reviewers raised against the code about to ship, and records a
conclusion on each. Filing reads those conclusions at publish.
"""

from __future__ import annotations

import click

from sbx_omnigent.pipeline.model import PipelineStage
from sbx_omnigent.runner.briefing import Briefing
from sbx_omnigent.runner.context import RunContext
from sbx_omnigent.runner.lineage import seed_from
from sbx_omnigent.runner.parsing.dispositions import (
    parse_blocking_dispositions,
    parse_dispositions,
)
from sbx_omnigent.runner.prompts.triage import verify_instruction
from sbx_omnigent.runner.records.results import NodeResult
from sbx_omnigent.runner.session_driver import SessionDriver
from sbx_omnigent.runner.triage import FindingTriage


class VerifyStage:
    """
    Check each raised finding against the code before it is filed.

    :param ctx: The run.
    :param triage: What there is to check, and where the conclusions
        are kept.
    :param driver: Creates the verifier's session and drives its turn.
    :param briefing: The approved plan of record, which the verifier
        weighs findings against.
    """

    def __init__(
        self,
        ctx: RunContext,
        *,
        triage: FindingTriage,
        driver: SessionDriver,
        briefing: Briefing,
    ) -> None:
        self.ctx = ctx
        self._triage = triage
        self._driver = driver
        self._briefing = briefing

    def run(self, stage: PipelineStage) -> None:
        """
        Drive the verifier's one turn, and record what it concluded.

        The gate exists because most non-blocking findings need no work
        and a human was deriving that one at a time, days later, without
        the branch in front of them. An agent holding the tree can do it
        while the context is still true.

        FAILS OPEN at every step. No findings, no agent, an empty reply,
        an unreadable one — each leaves the dispositions empty, and an
        empty disposition files everything exactly as before the gate
        existed. The gate may cost a wasted triage; it may not lose a
        finding.

        :param stage: The stage declaring ``verifies:``.
        """
        pending = self._triage.pending_findings()
        reports = self._triage.pending_blocking_reports()
        if not pending and not reports:
            return
        # Always a fresh clone: after a verify-gate fix this stage runs
        # again, and must read the branch as it now is, not the clone
        # its first run left behind.
        wt = self.ctx.worktrees.create_node_worktree(
            self.ctx.run_id, stage.id,
            from_node=seed_from(stage, self.ctx.nodes), replace=True,
        )
        session = self._driver.create(stage.run[0], wt, 'ro', stage.id)
        out = self._driver.drive(
            session,
            verify_instruction(
                pending, reports, self._briefing.approved_plan()
            ),
        )
        self.ctx.nodes[stage.id] = NodeResult(
            stage.id, 'verify', worktree=wt, session=session, output=out
        )
        if pending:
            kept = self._triage.record_dispositions(
                pending, parse_dispositions(out)
            )
            click.echo(
                f'[verify] {stage.id}: {len(pending)} finding(s) checked, '
                f'{kept} to file, {len(pending) - kept} withheld with a '
                f'recorded reason.'
            )
        if reports:
            claims = self._triage.record_blocking_dispositions(
                reports, parse_blocking_dispositions(out)
            )
            click.echo(
                f'[verify] {stage.id}: {len(reports)} blocking report(s) '
                f'read against the shipping code, {claims} claim(s) that '
                f'still reproduce.'
            )
