"""The plan gate: approval, consolidation, and the checks of a plan.

Run: python -m unittest tests.test_runner_plan_approval
"""

from __future__ import annotations

import threading
import unittest
from collections.abc import Callable
from unittest import mock

from sbx_omnigent.pipeline import PipelineStage, Subtask
from sbx_omnigent.runner.context import RunContext
from sbx_omnigent.runner.errors import PipelineRunError
from sbx_omnigent.runner.plan_approval.approval import PlanApproval
from sbx_omnigent.runner.plan_approval.source import SessionApproval
from sbx_omnigent.runner.progress import RunProgress
from sbx_omnigent.runner.prompts.checks import (
    _APPROVED_AS_IS,
    _PLAN_DECISION_PHRASES,
)
from sbx_omnigent.runner.prompts.plans import consolidation_instruction
from sbx_omnigent.runner.records.results import NodeResult
from sbx_omnigent.swarm_session import PlanDecision, SwarmSessionError
from tests.support.plans import plan_text

_PLAN = PipelineStage(id='plan', run=('planner',))
_CHECK = PipelineStage(id='plan-check', run=('checker',), checks='plan')
_CHECK_B = PipelineStage(id='plan-check-b', run=('checker',), checks='plan')


def _in_turn(label: str, nodes: list[tuple[str, Callable[[], None]]]) -> None:
    for _node, run in nodes:
        run()


class _GateTest(unittest.TestCase):
    def setUp(self) -> None:
        patcher = mock.patch('click.echo')
        patcher.start()
        self.addCleanup(patcher.stop)
        self.plan = plan_text(4000)
        self.sessions = mock.Mock()
        self.sessions.read_latest_reply.return_value = self.plan
        self.sessions.read_assistant_replies.return_value = []
        self.nodes: dict[str, NodeResult] = {}
        self.ctx = RunContext(
            config=mock.Mock(), worktrees=mock.Mock(),
            sessions=self.sessions, run_id='r1', nodes=self.nodes,
            stage_by_id={'plan': _PLAN}, lock=threading.RLock(),
            max_rounds=2,
        )
        self.progress = RunProgress()
        self.driver = mock.Mock()
        self.capture = mock.Mock()
        self.checks = mock.Mock()
        self.checks.plan_checks.return_value = []
        #: Each check's disputes, round by round.
        self.check_rounds: list[dict[str, tuple[str, ...]]] = []
        self.checks.run_plan_check.side_effect = self._run_check
        self.source = mock.Mock()
        self.source.wait.return_value = PlanDecision(self.plan, 'APPROVED')
        self.completed: set[str] = set()

    def _run_check(
        self, check: PipelineStage, plan: str
    ) -> tuple[str, ...]:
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
        )

    def decisions(self, *phrases: str) -> None:
        self.source.wait.side_effect = [
            PlanDecision(self.plan, phrase) for phrase in phrases
        ]

    def with_checks(self, *checks: PipelineStage) -> None:
        self.checks.plan_checks.return_value = list(checks)


class TestApprovalWithoutChecks(_GateTest):
    def test_the_consolidated_plan_is_the_plan_of_record(self) -> None:
        self.assertEqual(
            self.gate().await_approval('s-plan', 'draft', _PLAN), self.plan
        )

    def test_only_the_plain_phrase_releases_the_gate(self) -> None:
        self.gate().await_approval('s-plan', 'draft', _PLAN)
        self.source.wait.assert_called_once_with('s-plan', ('APPROVED',))

    def test_the_planner_is_driven_one_consolidation_turn(self) -> None:
        self.gate().await_approval('s-plan', 'draft', _PLAN)
        self.driver.drive.assert_called_once_with(
            's-plan', consolidation_instruction(None)
        )

    def test_a_short_reply_falls_back_to_the_approved_text(self) -> None:
        self.sessions.read_latest_reply.return_value = 'Approved, frozen.'
        self.assertEqual(
            self.gate().await_approval('s-plan', 'draft', _PLAN), self.plan
        )

    def test_no_plan_anywhere_stops_the_run(self) -> None:
        self.sessions.read_latest_reply.return_value = None
        self.source.wait.return_value = PlanDecision('', 'APPROVED')
        with self.assertRaises(PipelineRunError):
            self.gate().await_approval('s-plan', 'draft', _PLAN)


class TestTheWaitIsLost(_GateTest):
    def test_ctrl_c_keeps_the_conversation(self) -> None:
        self.source.wait.side_effect = KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.gate().await_approval('s-plan', 'draft', _PLAN)
        self.capture.turn.assert_called_once_with(
            's-plan', 'interrupted (Ctrl-C) awaiting plan approval'
        )

    def test_a_lost_session_keeps_the_conversation(self) -> None:
        self.source.wait.side_effect = SwarmSessionError('session gone')
        with self.assertRaises(SwarmSessionError):
            self.gate().await_approval('s-plan', 'draft', _PLAN)
        self.capture.turn.assert_called_once_with(
            's-plan', 'the planner session went away awaiting plan approval'
        )


class TestApprovalWithChecks(_GateTest):
    def test_the_override_phrase_is_accepted_too(self) -> None:
        self.with_checks(_CHECK)
        self.check_rounds = [{'plan-check': ()}]
        self.gate().await_approval('s-plan', 'draft', _PLAN)
        self.source.wait.assert_called_once_with(
            's-plan', _PLAN_DECISION_PHRASES
        )

    def test_a_clean_check_makes_the_plan_final(self) -> None:
        self.with_checks(_CHECK)
        self.check_rounds = [{'plan-check': ()}]
        self.assertEqual(
            self.gate().await_approval('s-plan', 'draft', _PLAN), self.plan
        )
        self.assertEqual(self.source.wait.call_count, 1)

    def test_override_before_any_dispute_still_checks(self) -> None:
        self.with_checks(_CHECK)
        self.decisions(_APPROVED_AS_IS)
        self.check_rounds = [{'plan-check': ()}]
        self.gate().await_approval('s-plan', 'draft', _PLAN)
        self.checks.run_plan_check.assert_called_once()

    def test_a_dispute_reopens_approval_and_rechecks(self) -> None:
        self.with_checks(_CHECK)
        self.decisions('APPROVED', 'APPROVED')
        self.check_rounds = [{'plan-check': ('wrong table',)},
                             {'plan-check': ()}]
        self.gate().await_approval('s-plan', 'draft', _PLAN)
        self.assertEqual(self.checks.run_plan_check.call_count, 2)

    def test_the_planner_is_given_the_reports(self) -> None:
        self.with_checks(_CHECK)
        self.decisions('APPROVED', 'APPROVED')
        self.check_rounds = [{'plan-check': ('wrong table',)},
                             {'plan-check': ()}]
        self.gate().await_approval('s-plan', 'draft', _PLAN)
        told = self.driver.drive.call_args_list[1].args[1]
        self.assertIn('--- plan-check ---\nplan-check report', told)

    def test_override_after_a_dispute_skips_the_recheck(self) -> None:
        self.with_checks(_CHECK)
        self.decisions('APPROVED', _APPROVED_AS_IS)
        self.check_rounds = [{'plan-check': ('wrong table',)}]
        self.assertEqual(
            self.gate().await_approval('s-plan', 'draft', _PLAN), self.plan
        )
        self.assertEqual(self.checks.run_plan_check.call_count, 1)


class TestCheckingAPlan(_GateTest):
    def test_every_check_naming_the_plan_runs(self) -> None:
        self.with_checks(_CHECK, _CHECK_B)
        self.check_rounds = [{'plan-check': (), 'plan-check-b': ()}]
        self.gate().check(_PLAN, 'the plan')
        self.assertEqual(
            [c.args for c in self.checks.run_plan_check.call_args_list],
            [(_CHECK, 'the plan'), (_CHECK_B, 'the plan')],
        )

    def test_disputes_come_back_check_by_check(self) -> None:
        self.with_checks(_CHECK, _CHECK_B)
        self.check_rounds = [{'plan-check': ('a', 'b'),
                              'plan-check-b': ('c',)}]
        self.assertEqual(
            self.gate().check(_PLAN, 'the plan'),
            [('plan-check', 'a'), ('plan-check', 'b'),
             ('plan-check-b', 'c')],
        )

    def test_the_checks_are_marked_complete(self) -> None:
        self.with_checks(_CHECK, _CHECK_B)
        self.check_rounds = [{'plan-check': (), 'plan-check-b': ()}]
        self.gate().check(_PLAN, 'the plan')
        self.assertEqual(self.completed, {'plan-check', 'plan-check-b'})

    def test_a_plan_no_check_names_passes(self) -> None:
        self.assertEqual(self.gate().check(_PLAN, 'the plan'), [])


class TestTheConsolidationScope(unittest.TestCase):
    def test_a_module_planner_designs_only_its_module(self) -> None:
        told = consolidation_instruction(Subtask('m6a', 'ingest the feed'))
        self.assertIn('module [m6a] — ingest the feed', told)

    def test_a_module_planner_hands_on_its_decisions(self) -> None:
        told = consolidation_instruction(Subtask('m6a', 'ingest the feed'))
        self.assertIn('DECISIONS FOR LATER MODULES:', told)

    def test_a_module_planner_lists_no_increments(self) -> None:
        told = consolidation_instruction(Subtask('m6a', 'ingest the feed'))
        self.assertNotIn('SUBTASKS:', told)


class TestTheSessionSource(unittest.TestCase):
    def test_it_waits_on_the_phrases_given(self) -> None:
        sessions = mock.Mock()
        sessions.wait_for_plan_decision.return_value = PlanDecision(
            'the plan', 'APPROVED'
        )
        decision = SessionApproval(sessions).wait('s-plan', ('APPROVED',))
        sessions.wait_for_plan_decision.assert_called_once_with(
            's-plan', approval_phrases=('APPROVED',)
        )
        self.assertEqual(decision.phrase, 'APPROVED')


if __name__ == '__main__':
    unittest.main()
