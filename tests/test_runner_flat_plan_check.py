"""A flat campaign checks its shared plan once, never per module.

A flat campaign plans once, up front, for every module, and the plan's
``checks:`` stage runs inside that plan's approval. Each module runs
its own copy of the build stages, and the plan check was among them:
live (k8s-paging-1), module k8s-paging's ``k8s-paging-plan-check``
checked the shared, approved plan again with nobody in its planning
session, found two claims the approval's own check had passed, and
stopped the run before anything was built.

Run: python -m unittest tests.test_runner_flat_plan_check
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from sbx_omnigent.pipeline.load import load_pipeline
from sbx_omnigent.pipeline.model import PipelineConfig
from sbx_omnigent.runner.run import PipelineRunner
from sbx_omnigent.runner.stage_kinds import checks_a_planner

_PIPELINE = """\
name: camp
repo: ./proj
task: |
  build the whole thing
agents:
  plan: {template: planner}
  pchk: {template: plan-checker}
  other: {template: plan-checker}
  tw: {template: tdd-writer}
  build: {template: coder}
stages:
  - {id: plan, run: plan}
PLAN_CHECKS
  - {id: tests, run: tw, write: true, needs: [plan]}
  - {id: build, run: build, write: true, from: tests, needs: [plan]}
"""

_ONE = '  - {id: plan-check, run: pchk, checks: plan, needs: [plan]}'

_TWO = (
    '  - id: plan-checks\n'
    '    parallel:\n'
    '      - {id: pc-a, run: pchk, checks: plan, needs: [plan]}\n'
    '      - {id: pc-b, run: other, checks: plan, needs: [plan]}'
)


def _config(plan_checks: str) -> PipelineConfig:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / 'pipeline.yaml'
        path.write_text(
            _PIPELINE.replace('PLAN_CHECKS', plan_checks), encoding='utf-8'
        )
        return load_pipeline(path)


class _Drive(unittest.TestCase):
    """Runs the top level with the stages and the campaign faked."""

    def drive(self, plan_checks: str, *, modules: int) -> None:
        config = _config(plan_checks)
        runner = PipelineRunner(
            config, session_client=mock.Mock(),
            worktree_manager=mock.Mock(name='worktrees'), run_id='r1',
            agent_ids={name: f'ag-{name}' for name in config.agents},
            swap_age_s=lambda: 0.0,
        )
        self.top: list[str] = []
        runner._progress.subtasks = [mock.Mock() for _ in range(modules)]
        self.campaign = mock.Mock(name='campaign')
        self.campaign.applies.side_effect = (
            lambda build: modules >= 2 and bool(build)
        )
        fakes = {
            '_exec_top_level': mock.Mock(
                side_effect=lambda stage: self.top.append(stage.id)
            ),
            '_campaign': self.campaign,
            '_disposal': mock.Mock(name='disposal'),
            '_publish': mock.Mock(name='publish'),
            '_verify_publish_target': mock.Mock(name='verify target'),
        }
        for name, fake in fakes.items():
            patcher = mock.patch.object(runner, name, fake)
            patcher.start()
            self.addCleanup(patcher.stop)
        runner._drive_to_completion()

    def looped(self) -> list[str]:
        """:returns: The stage ids each module would run."""
        (call,) = self.campaign.run.call_args_list
        return [stage.id for stage in call.args[0]]


class TestAFlatCampaign(_Drive):
    def test_no_module_runs_the_plan_check(self) -> None:
        self.drive(_ONE, modules=2)
        self.assertEqual(self.looped(), ['tests', 'build'])

    def test_the_plan_check_runs_with_the_plan(self) -> None:
        self.drive(_ONE, modules=2)
        self.assertEqual(self.top, ['plan', 'plan-check'])

    def test_side_by_side_plan_checks_stay_out_too(self) -> None:
        self.drive(_TWO, modules=2)
        self.assertEqual(self.looped(), ['tests', 'build'])
        self.assertEqual(self.top, ['plan', 'plan-checks'])


class TestASinglePass(_Drive):
    def test_the_plan_check_still_runs_once_before_the_build(self) -> None:
        self.drive(_ONE, modules=1)
        self.assertEqual(self.top, ['plan', 'plan-check', 'tests', 'build'])
        self.campaign.run.assert_not_called()


class TestChecksAPlanner(unittest.TestCase):
    def setUp(self) -> None:
        self.config = _config(_TWO)
        self.stages = {stage.id: stage for stage in self.config.stages}

    def test_a_group_of_plan_checks_does(self) -> None:
        self.assertTrue(
            checks_a_planner(self.stages['plan-checks'], self.config)
        )

    def test_the_planner_itself_does_not(self) -> None:
        self.assertFalse(checks_a_planner(self.stages['plan'], self.config))

    def test_a_writer_does_not(self) -> None:
        self.assertFalse(checks_a_planner(self.stages['tests'], self.config))

    def test_a_single_plan_check_does(self) -> None:
        config = _config(_ONE)
        stage = next(s for s in config.stages if s.id == 'plan-check')
        self.assertTrue(checks_a_planner(stage, config))


if __name__ == '__main__':
    unittest.main()
