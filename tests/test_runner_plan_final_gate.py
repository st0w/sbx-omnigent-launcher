"""The final gate: a plan settled in its session waits for it.

Run: python -m unittest tests.test_runner_plan_final_gate
"""

from __future__ import annotations

import unittest
from unittest import mock

from sbx_omnigent.pipeline.model import PipelineStage, Subtask
from sbx_omnigent.runner.plan_approval.approved import (
    ApprovedPlan,
    ChangesAsked,
)
from sbx_omnigent.runner.prompts.checks import _APPROVED_AS_IS
from sbx_omnigent.runner.prompts.plans import github_changes_instruction
from tests.support.plan_gate import CHECK, PROPOSAL, GateTest

#: A module's planner as a per-module campaign runs it: the stage's
#: namespaced copy, whose id names the module already.
_MODULE_PLAN = PipelineStage(id='m0-plan', run=('planner',))

_APPROVED = ApprovedPlan(
    review=9, url='https://github.com/o/r/pull/7#pullrequestreview-9',
    pull=7, commit='a' * 40, approver=1001,
)


class _FinalGateTest(GateTest):
    def setUp(self) -> None:
        super().setUp()
        self.ctx.config.plan_artifact = 'docs/plans/app.md'
        self.ctx.config.subtasks = []
        self.final_gate = mock.Mock()
        self.final_gate.approve.side_effect = self._gate
        #: What the gate answers, call by call: ``None`` approves.
        self.answers: list[str | None] = [None]

    def _gate(
        self, *args: object, **kwargs: object
    ) -> ApprovedPlan | ChangesAsked:
        self.events.append('gate')
        asked = self.answers.pop(0)
        return _APPROVED if asked is None else ChangesAsked(asked)


class TestTheGateHoldsTheFinalPlan(_FinalGateTest):
    def test_it_gets_the_plan_settled_in_the_session(self) -> None:
        plan = self.approve()
        self.final_gate.approve.assert_called_once_with(
            's-plan', 'plan', 'docs/plans/app.md', plan, accepted=[]
        )

    def test_it_comes_after_the_check(self) -> None:
        self.with_checks(CHECK)
        self.check_rounds = [{'plan-check': ()}]
        self.approve()
        self.assertEqual(self.events[-1], 'gate')
        self.assertIn('check', self.events)

    def test_disputes_accepted_as_is_go_with_the_plan(self) -> None:
        self.with_checks(CHECK)
        self.decisions((self.plan, 'APPROVED'), (PROPOSAL, _APPROVED_AS_IS))
        self.check_rounds = [{'plan-check': ('wrong table',)}]
        self.approve()
        self.assertEqual(
            self.final_gate.approve.call_args.kwargs['accepted'],
            ['plan-check: wrong table'],
        )

    def in_module(self) -> None:
        module = Subtask(id='m0', title='core')
        self.ctx.config.subtasks = [module]
        self.progress.active_subtask = module

    def test_a_module_plan_is_named_for_its_node(self) -> None:
        self.in_module()
        self.approve(_MODULE_PLAN)
        self.assertEqual(self.final_gate.approve.call_args.args[1], 'm0-plan')

    def test_a_module_plan_is_placed_for_its_module(self) -> None:
        self.in_module()
        self.approve(_MODULE_PLAN)
        self.assertEqual(
            self.final_gate.approve.call_args.args[2], 'docs/plans/app-m0.md'
        )

    def test_the_approval_is_kept_under_the_plans_node(self) -> None:
        self.approve()
        self.assertEqual(self.last_gate.approvals, {'plan': _APPROVED})

    def test_a_modules_approval_is_kept_under_its_node(self) -> None:
        self.in_module()
        self.approve(_MODULE_PLAN)
        self.assertEqual(list(self.last_gate.approvals), ['m0-plan'])

    def test_ctrl_c_in_the_gate_stops_the_run(self) -> None:
        self.final_gate.approve.side_effect = KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.approve()


class TestChangesAskedAtTheGate(_FinalGateTest):
    def setUp(self) -> None:
        super().setUp()
        self.answers = ['Split section 2.', None]
        self.decisions((self.plan, 'APPROVED'), (self.rewrite, 'APPROVED'))

    def test_the_planner_is_given_them_with_the_version(self) -> None:
        self.approve()
        self.assertEqual(
            self.told[0],
            github_changes_instruction('Split section 2.', 1, self.plan),
        )

    def test_the_plan_settled_again_goes_back_to_the_gate(self) -> None:
        self.assertEqual(self.approve(), self.rewrite)
        self.assertEqual(
            [c.args[3] for c in self.final_gate.approve.call_args_list],
            [self.plan, self.rewrite],
        )

    def test_its_versions_number_on(self) -> None:
        self.approve()
        self.assertEqual(
            [v.number for v in self.last_gate.history['plan']], [1, 2]
        )

    def test_nothing_written_asks_the_planner_to_ask(self) -> None:
        self.answers = ['', None]
        self.approve()
        self.assertIn('ask them what to change', self.told[0])


class TestTheSessionIsToldWhatComesNext(_FinalGateTest):
    def test_the_final_notice_names_github(self) -> None:
        self.approve()
        self.assertIn(
            'The plan is final: approve it on GitHub to start the build',
            self.headlines(),
        )

    def test_a_passed_check_names_github(self) -> None:
        self.with_checks(CHECK)
        self.check_rounds = [{'plan-check': ()}]
        self.approve()
        self.assertTrue(
            self.notices[-1][1].endswith(
                'Approve it on GitHub to start the build.'
            )
        )

    def test_the_opening_notice_names_github(self) -> None:
        self.approve()
        self.assertIn('on GitHub', self.notices[0][1])


class TestWithoutAGate(GateTest):
    def test_the_pipeline_moves_on(self) -> None:
        self.approve()
        self.assertIn(
            'The plan is final: the pipeline moves on', self.headlines()
        )

    def test_a_passed_check_says_so(self) -> None:
        self.with_checks(CHECK)
        self.check_rounds = [{'plan-check': ()}]
        self.approve()
        self.assertTrue(
            self.notices[-1][1].endswith('The pipeline moves on.')
        )


if __name__ == '__main__':
    unittest.main()
