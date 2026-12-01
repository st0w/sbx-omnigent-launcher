"""A plan's versions survive in the run state, to be committed later.

A module publishes long after its plan was approved, and possibly after
a resume, so the versions the gate kept travel through the run state to
the records committed at publish.

Run: python -m unittest tests.test_runner_plan_history_state
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from sbx_omnigent.pipeline.load import load_pipeline
from sbx_omnigent.runner.plan_approval.versions import PlanVersion
from sbx_omnigent.runner.run import PipelineRunner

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

_HISTORY = {'plan': (
    PlanVersion(1, 'v1', 'approved'), PlanVersion(2, 'v2', 'edited'),
)}


class TestThePlanHistoryIsKept(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / 'pipeline.yaml'
        path.write_text(_PIPELINE, encoding='utf-8')
        self.config = load_pipeline(path)

    def runner(self, *, resume: bool = False) -> PipelineRunner:
        self.wt = mock.Mock(name='worktrees')
        return PipelineRunner(
            self.config, session_client=mock.Mock(),
            worktree_manager=self.wt, run_id='r1',
            agent_ids={'plan': 'ag-plan', 'build': 'ag-build'},
            resume=resume, swap_age_s=lambda: 0.0,
        )

    def test_it_is_written_into_the_run_state(self) -> None:
        runner = self.runner()
        runner._plan.history = dict(_HISTORY)
        self.assertEqual(
            runner._state_payload()['plan_history']['plan'][1],
            {'number': 2, 'text': 'v2', 'source': 'edited'},
        )

    def test_a_resume_hands_it_to_the_records(self) -> None:
        first = self.runner()
        first._plan.history = dict(_HISTORY)
        resumed = self.runner(resume=True)
        self.wt.read_run_state.return_value = first._state_payload()
        with mock.patch('click.echo'):
            resumed._load_state()
        self.assertEqual(resumed._records._plan_history(), _HISTORY)


if __name__ == '__main__':
    unittest.main()
