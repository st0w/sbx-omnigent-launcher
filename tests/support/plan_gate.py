"""The plan gate under test: a session, a source and checks, faked.

Shared by the tests of the gate itself and of its edit rounds.
"""

from __future__ import annotations

import threading
import unittest
from collections.abc import Callable
from unittest import mock

from sbx_omnigent.pipeline.model import PipelineStage
from sbx_omnigent.runner.context import RunContext
from sbx_omnigent.runner.plan_approval.approval import PlanApproval
from sbx_omnigent.runner.progress import RunProgress
from sbx_omnigent.runner.records.results import NodeResult
from sbx_omnigent.runner.records.reviews import ReviewRecord
from sbx_omnigent.swarm_session import PlanDecision
from tests.support.plans import plan_text

PLAN = PipelineStage(id='plan', run=('planner',))
CHECK = PipelineStage(id='plan-check', run=('checker',), checks='plan')
CHECK_B = PipelineStage(id='plan-check-b', run=('checker',), checks='plan')

#: A planner's change proposal: what a human approves after a dispute.
PROPOSAL = 'I will change the table name in section 2. Approve?'


def _in_turn(label: str, nodes: list[tuple[str, Callable[[], None]]]) -> None:
    for _node, run in nodes:
        run()


class GateTest(unittest.TestCase):
    def setUp(self) -> None:
        patcher = mock.patch('click.echo')
        patcher.start()
        self.addCleanup(patcher.stop)
        self.plan = plan_text(4000, 'TABLE ports')
        self.rewrite = plan_text(4000, 'TABLE port_ranges')
        self.events: list[str] = []
        self.notices: list[tuple[str, str]] = []
        self.sessions = mock.Mock()
        self.sessions.read_latest_reply.return_value = self.rewrite
        self.sessions.read_assistant_replies.return_value = []
        self.sessions.post_notice.side_effect = self._notice
        self.driver = mock.Mock()
        #: Each turn the planner was driven with.
        self.told: list[str] = []
        self.driver.drive.side_effect = self._drive
        self.nodes: dict[str, NodeResult] = {}
        self.wt = mock.Mock()
        self.ctx = RunContext(
            config=mock.Mock(), worktrees=self.wt,
            sessions=self.sessions, run_id='r1', nodes=self.nodes,
            stage_by_id={'plan': PLAN}, lock=threading.RLock(),
            max_rounds=2,
        )
        self.progress = RunProgress()
        self.capture = mock.Mock()
        self.checks = mock.Mock()
        self.checks.plan_checks.return_value = []
        #: Each check's disputes, round by round.
        self.check_rounds: list[dict[str, tuple[str, ...]]] = []
        #: ``(plan, note)`` each check was given.
        self.checked: list[tuple[str, str]] = []
        self.checks.run_plan_check.side_effect = self._run_check
        self.source = mock.Mock()
        #: The final gate after the session, if the test sets one.
        self.final_gate: mock.Mock | None = None
        self.decisions((self.plan, 'APPROVED'))
        self.completed: set[str] = set()
        #: The run's review records, which a resume's proof reads.
        self.reviews: list[ReviewRecord] = []

    def _notice(self, session: str, headline: str, details: str = '') -> bool:
        self.events.append(f'notice {headline}')
        self.notices.append((headline, details))
        return True

    def _drive(self, session: str, text: str) -> None:
        self.events.append('drive')
        self.told.append(text)

    def _run_check(
        self, check: PipelineStage, plan: str, *, note: str = ''
    ) -> tuple[str, ...]:
        self.events.append('check')
        self.checked.append((plan, note))
        claims = self.check_rounds[0].pop(check.id)
        if not self.check_rounds[0]:
            self.check_rounds.pop(0)
        self.nodes[check.id] = NodeResult(
            check.id, 'check', output=f'{check.id} report'
        )
        return claims

    def gate(self) -> PlanApproval:
        return PlanApproval(
            self.ctx, progress=self.progress, driver=self.driver,
            capture=self.capture, checks=self.checks, source=self.source,
            parallel=_in_turn, complete=self.completed.update,
            save_state=lambda: self.events.append('save'),
            reviews=lambda: self.reviews,
            final_gate=self.final_gate,
        )

    def approve(self, stage: PipelineStage = PLAN) -> str:
        self.last_gate = self.gate()
        return self.last_gate.await_approval('s-plan', stage)

    def decisions(self, *pairs: tuple[str, str]) -> None:
        self.source.wait.side_effect = [
            PlanDecision(text, phrase) for text, phrase in pairs
        ]

    def with_checks(self, *checks: PipelineStage) -> None:
        self.checks.plan_checks.return_value = list(checks)

    def headlines(self) -> list[str]:
        return [headline for headline, _details in self.notices]
