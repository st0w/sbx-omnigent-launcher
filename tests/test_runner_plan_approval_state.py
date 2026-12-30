"""A plan's approval on GitHub is kept in the run state, and checked.

The run keeps where each approval is, so the plan of record's commit
can link it after a resume, and a resume in ``github`` mode checks it
on GitHub again before building on the plan.

Run: python -m unittest tests.test_runner_plan_approval_state
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from sbx_omnigent.pipeline.load import load_pipeline
from sbx_omnigent.runner.errors import PipelineRunError
from sbx_omnigent.runner.plan_approval.approved import ApprovedPlan
from sbx_omnigent.runner.plan_approval.restored import SettledPlan
from sbx_omnigent.runner.records.results import NodeResult
from sbx_omnigent.runner.run import PipelineRunner
from sbx_omnigent.runner.state import decode

_PIPELINE = """\
name: app
repo: ./proj
task: |
  add parse_ports
agents:
  plan: {template: planner}
  build: {template: coder}
stages:
  - {id: plan, run: plan}
  - {id: build, run: build, write: true, needs: [plan]}
"""

_SETTLED = SettledPlan(number=2, accepted=(('plan-check', 'wrong'),))

_APPROVED = ApprovedPlan(
    review=9, url='https://github.com/o/r/pull/7#pullrequestreview-9',
    pull=7, commit='a' * 40, approver=1001,
)


class _StateCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / 'pipeline.yaml'
        path.write_text(_PIPELINE, encoding='utf-8')
        self.config = load_pipeline(path)
        echo = mock.patch('click.echo')
        echo.start()
        self.addCleanup(echo.stop)

    def runner(
        self, *, resume: bool = False, gate: mock.Mock | None = None
    ) -> PipelineRunner:
        self.wt = mock.Mock(name='worktrees')
        return PipelineRunner(
            self.config, session_client=mock.Mock(),
            worktree_manager=self.wt, run_id='r1',
            agent_ids={'plan': 'ag-plan', 'build': 'ag-build'},
            resume=resume, swap_age_s=lambda: 0.0, final_gate=gate,
        )

    def planned(self) -> dict:
        """:returns: The state of a run whose planning finished."""
        first = self.runner()
        first._plan.approvals = {'plan': _APPROVED}
        first._completed.add('plan')
        first._nodes['plan'] = NodeResult('plan', 'reader', output='PLAN')
        first._progress.plan_of_record = 'PLAN'
        return first._checkpoint.payload()

    def resume(self, payload: dict, gate: mock.Mock | None) -> PipelineRunner:
        resumed = self.runner(resume=True, gate=gate)
        self.wt.read_run_state.return_value = payload
        resumed._checkpoint.restore()
        return resumed


class TestTheApprovalIsKept(_StateCase):
    def test_it_is_written_into_the_run_state(self) -> None:
        self.assertEqual(
            self.planned()['plan_approvals'],
            {'plan': _APPROVED.model_dump(mode='json')},
        )

    def test_a_resume_hands_it_to_the_records(self) -> None:
        resumed = self.resume(self.planned(), None)
        self.assertEqual(
            resumed._records._plan_approvals(), {'plan': _APPROVED}
        )

    def test_a_malformed_entry_is_dropped(self) -> None:
        payload = self.planned()
        payload['plan_approvals']['m0-plan'] = {'review': 'nine'}
        self.assertEqual(
            decode(payload, 'r1').plan_approvals, {'plan': _APPROVED}
        )


class TestTheSettledVersionIsKept(_StateCase):
    def test_it_is_written_into_the_run_state(self) -> None:
        first = self.runner()
        first._plan.settled = {'plan': _SETTLED}
        self.assertEqual(
            first._checkpoint.payload()['plan_settled'],
            {'plan': _SETTLED.model_dump(mode='json')},
        )

    def test_a_resume_restores_it(self) -> None:
        first = self.runner()
        first._plan.settled = {'plan': _SETTLED}
        resumed = self.resume(first._checkpoint.payload(), None)
        self.assertEqual(resumed._plan.settled, {'plan': _SETTLED})

    def test_a_malformed_entry_is_dropped(self) -> None:
        first = self.runner()
        first._plan.settled = {'plan': _SETTLED}
        payload = first._checkpoint.payload()
        payload['plan_settled']['m0-plan'] = {'number': 'two'}
        self.assertEqual(
            decode(payload, 'r1').plan_settled, {'plan': _SETTLED}
        )

    def test_state_from_before_it_restores_none(self) -> None:
        payload = self.runner()._checkpoint.payload()
        del payload['plan_settled']
        self.assertEqual(decode(payload, 'r1').plan_settled, {})


class TestAResumeChecksIt(_StateCase):
    def setUp(self) -> None:
        super().setUp()
        self.gate = mock.Mock(name='gate')

    def test_the_gate_checks_the_finished_plan(self) -> None:
        self.resume(self.planned(), self.gate)
        self.gate.confirm.assert_called_once_with(
            'plan', _APPROVED, 'docs/plans/app.md', 'PLAN'
        )

    def test_a_plan_with_no_approval_recorded_is_refused(self) -> None:
        payload = self.planned()
        payload['plan_approvals'] = {}
        with self.assertRaisesRegex(PipelineRunError, 'no approval'):
            self.resume(payload, self.gate)

    def test_an_approval_that_does_not_hold_is_refused(self) -> None:
        self.gate.confirm.side_effect = PipelineRunError('withdrawn')
        with self.assertRaisesRegex(PipelineRunError, 'withdrawn'):
            self.resume(self.planned(), self.gate)

    def test_without_a_gate_nothing_is_checked(self) -> None:
        payload = self.planned()
        payload['plan_approvals'] = {}
        self.resume(payload, None)

    def test_a_run_still_planning_checks_nothing(self) -> None:
        payload = self.runner()._checkpoint.payload()
        self.resume(payload, self.gate)
        self.gate.confirm.assert_not_called()


if __name__ == '__main__':
    unittest.main()
