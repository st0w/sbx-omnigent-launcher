"""How a run ends: its status record, and the command's exit status.

A blocked run used to exit 0, like a completed one, and a run error
ended in a traceback. An agent that starts a run could tell them apart
only by reading the console.

Run: python -m unittest tests.test_runner_run_outcome
"""

from __future__ import annotations

import contextlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import click
from click.testing import CliRunner, Result

from sbx_omnigent import run_image
from sbx_omnigent.pipeline.load import load_pipeline
from sbx_omnigent.pipeline.model import PipelineStage
from sbx_omnigent.runner import cli
from sbx_omnigent.runner.errors import PipelineRunError
from sbx_omnigent.runner.records.results import RunResult
from sbx_omnigent.runner.run import PipelineRunner
from sbx_omnigent.runner.run_folder import RUNS_DIR
from sbx_omnigent.runner.status import RunStatus, plan_digest, status_path

_SERVER = 'http://127.0.0.1:6767'

_PIPELINE = """\
name: app
repo: ./proj
publish: local
task: |
  add parse_ports
agents:
  plan: {template: planner}
  build: {template: coder}
stages:
  - {id: plan, run: plan}
  - {id: build, run: build, write: true, needs: [plan]}
"""


class _RunnerTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.path = status_path(str(self.root), 'r1')

    def runner(
        self, text: str = _PIPELINE, *, resume: bool = False
    ) -> PipelineRunner:
        (self.root / 'pipeline.yaml').write_text(text, encoding='utf-8')
        config = load_pipeline(self.root / 'pipeline.yaml')
        self.wt = mock.Mock(name='worktrees')
        self.status = RunStatus(self.path, run_id='r1', pipeline='app')
        return PipelineRunner(
            config, session_client=mock.Mock(), worktree_manager=self.wt,
            run_id='r1', agent_ids={n: f'ag-{n}' for n in config.agents},
            resume=resume, swap_age_s=lambda: 0.0, status=self.status,
        )

    def written(self) -> dict:
        return json.loads(Path(self.path).read_text(encoding='utf-8'))


class TestTheRunsImageIsRecorded(_RunnerTest):
    """Each of the run's agent VMs boots the image recorded in its
    folder, on a fresh start and on a resume alike."""

    def start(self, *, resume: bool = False) -> PipelineRunner:
        runner = self.runner(resume=resume)
        ended = RunResult(run_id='r1', status='completed')
        with mock.patch.object(
            runner, '_drive_to_completion', return_value=ended
        ), mock.patch.object(runner._checkpoint, 'restore'):
            runner.run()
        return runner

    def test_it_is_recorded_before_the_run_drives(self) -> None:
        for resume in (False, True):
            with self.subTest(resume=resume):
                self.start(resume=resume)
                self.wt.write_run_artifact.assert_any_call(
                    'r1', run_image.RECORD, run_image.render(None)
                )

    def test_a_record_that_cannot_be_written_stops_the_run(self) -> None:
        runner = self.runner()
        self.wt.write_run_artifact.return_value = False
        with (
            mock.patch.object(runner, '_drive_to_completion') as drive,
            self.assertRaises(PipelineRunError) as caught,
        ):
            runner.run()
        self.assertIn(
            "could not record the run's image", str(caught.exception)
        )
        drive.assert_not_called()


class TestTheRecordedOutcome(_RunnerTest):
    def finish(self, status: str, blocked: str | None = None) -> dict:
        runner = self.runner()
        runner._publisher.published = ['https://pr/1']
        ended = RunResult(run_id='r1', status=status, blocked_stage=blocked)
        with mock.patch.object(
            runner, '_drive_to_completion', return_value=ended
        ):
            runner.run()
        return self.written()

    def test_a_completed_run(self) -> None:
        record = self.finish('completed')
        self.assertEqual(
            (record['outcome'], record['published']),
            ('completed', ['https://pr/1']),
        )

    def test_a_blocked_run_names_its_gate(self) -> None:
        record = self.finish('blocked', 'review')
        self.assertEqual(
            (record['outcome'], record['blocked_stage']),
            ('blocked', 'review'),
        )

    def test_a_failed_run_keeps_its_error_and_raises(self) -> None:
        runner = self.runner()
        with (
            mock.patch.object(
                runner, '_drive_to_completion',
                side_effect=PipelineRunError('turn timed out'),
            ),
            self.assertRaises(PipelineRunError),
        ):
            runner.run()
        self.assertEqual(
            self.written()['error'], 'PipelineRunError: turn timed out'
        )

    def test_ctrl_c_is_interrupted(self) -> None:
        runner = self.runner()
        with (
            mock.patch.object(
                runner, '_drive_to_completion',
                side_effect=KeyboardInterrupt,
            ),
            self.assertRaises(KeyboardInterrupt),
        ):
            runner.run()
        self.assertEqual(self.written()['outcome'], 'interrupted')

    def test_a_provision_only_run_is_provisioned(self) -> None:
        runner = self.runner(
            _PIPELINE.replace('task: |\n  add parse_ports\n', '')
        )
        provisioned = RunResult(run_id='r1', status='provisioned')
        with mock.patch.object(
            runner._provisioner, 'run', return_value=provisioned
        ):
            runner.run()
        self.assertEqual(self.written()['outcome'], 'provisioned')


class TestWhenTheRunIsClaimed(_RunnerTest):
    def test_a_fresh_run_whose_clone_fails_is_failed(self) -> None:
        # Not left behind the outcome of an earlier run of this id.
        runner = self.runner()
        self.wt.create_run.side_effect = click.ClickException('no mirror')
        with self.assertRaises(click.ClickException):
            runner.run()
        self.assertEqual(self.written()['outcome'], 'failed')

    def test_a_refused_resume_leaves_the_last_record(self) -> None:
        Path(self.path).write_text('{"outcome": "blocked"}')
        runner = self.runner(resume=True)
        self.wt.create_run.side_effect = click.ClickException('no hub')
        with self.assertRaises(click.ClickException):
            runner.run()
        self.assertEqual(self.written(), {'outcome': 'blocked'})

    def test_a_resume_says_so(self) -> None:
        runner = self.runner(resume=True)
        ended = RunResult(run_id='r1', status='completed')
        with (
            mock.patch.object(runner._checkpoint, 'restore'),
            mock.patch.object(
                runner, '_drive_to_completion', return_value=ended
            ),
        ):
            runner.run()
        self.assertTrue(self.written()['resumed'])


class TestEachStage(_RunnerTest):
    def run_stage(self, stage_id: str) -> dict:
        runner = self.runner()
        seen: dict = {}

        def executed(stage: PipelineStage) -> None:
            seen.update(self.status.record)
            runner._progress.plan_of_record = 'THE PLAN'

        with mock.patch.object(
            runner._stages, 'exec_stage', side_effect=executed
        ):
            runner._stages.exec_top_level(runner._stage_by_id[stage_id])
        return seen

    def test_a_planner_is_planning_while_it_runs(self) -> None:
        self.assertEqual(self.run_stage('plan')['phase'], 'planning')

    def test_the_plan_in_force_is_recorded_after_it(self) -> None:
        self.run_stage('plan')
        self.assertEqual(
            self.written()['plan_digest'], plan_digest('THE PLAN')
        )

    def test_a_writer_is_building(self) -> None:
        seen = self.run_stage('build')
        self.assertEqual(
            (seen['phase'], seen['stage']), ('building', 'build')
        )

    def test_no_other_stage_records_a_plan(self) -> None:
        self.run_stage('build')
        self.assertIsNone(self.written()['plan_digest'])


class TestTheExitStatus(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.config = self.root / 'pipeline.yaml'
        self.config.write_text('name: app\n')

    def invoke(self, outcome: RunResult | BaseException) -> Result:
        loaded = mock.Mock(name='config', turn_timeout=None)
        loaded.name = 'app'
        loaded.base_branch = 'main'
        runner = mock.Mock(name='runner')
        if isinstance(outcome, BaseException):
            runner.run.side_effect = outcome
        else:
            runner.run.return_value = outcome
        replaced: dict[str, mock.Mock] = {
            'load_pipeline': mock.Mock(return_value=loaded),
            'session_client': mock.Mock(),
            'preflight_sbx': mock.Mock(),
            'resolve_publish_token': mock.Mock(),
            'read_operator_egress': mock.Mock(return_value=None),
            'preflight_egress': mock.Mock(),
            'preflight_disk': mock.Mock(),
            'preflight_codex_auth': mock.Mock(),
            'preflight_codex_login': mock.Mock(),
            'ensure_pipeline_image': mock.Mock(),
            'install_agents': mock.Mock(return_value={}),
            'PipelineRunner': mock.Mock(return_value=runner),
            'agy': mock.Mock(),
        }
        with contextlib.ExitStack() as stack:
            self.patched = {
                name: stack.enter_context(mock.patch.object(cli, name, new))
                for name, new in replaced.items()
            }
            return CliRunner().invoke(cli.main, [
                '-c', str(self.config), '--server', _SERVER,
                '--canonical-root', str(self.root),
                '--worktree-root', str(self.root),
                '--run-id', 'm6', '--skip-disk-check', '--skip-agy-check',
            ])

    def test_a_completed_run_exits_0(self) -> None:
        result = self.invoke(RunResult(run_id='m6', status='completed'))
        self.assertEqual(result.exit_code, 0, result.output)

    def test_a_provisioned_run_exits_0(self) -> None:
        result = self.invoke(RunResult(run_id='m6', status='provisioned'))
        self.assertEqual(result.exit_code, 0, result.output)

    def test_a_blocked_run_exits_3(self) -> None:
        result = self.invoke(
            RunResult(run_id='m6', status='blocked', blocked_stage='review')
        )
        self.assertEqual(result.exit_code, cli.EXIT_BLOCKED, result.output)
        self.assertEqual(cli.EXIT_BLOCKED, 3)
        self.assertIn('blocked at: review', result.output)

    def test_a_failed_run_exits_1_with_its_message(self) -> None:
        result = self.invoke(PipelineRunError('turn timed out'))
        self.assertEqual(result.exit_code, 1)
        self.assertIn('Error: the run failed: turn timed out', result.output)
        self.assertIsInstance(result.exception, SystemExit)

    def test_another_error_is_not_dressed_up(self) -> None:
        # A fault in the runner keeps its traceback.
        result = self.invoke(RuntimeError('bug'))
        self.assertIsInstance(result.exception, RuntimeError)

    def test_the_record_is_beside_the_run_folder(self) -> None:
        self.invoke(RunResult(run_id='m6', status='completed'))
        status = self.patched['PipelineRunner'].call_args.kwargs['status']
        status.start(resumed=False)
        self.assertTrue(
            (self.root / RUNS_DIR / 'app' / 'm6.status.json').is_file()
        )

    def test_an_existing_run_is_refused_before_anything_runs(self) -> None:
        (self.root / RUNS_DIR / 'app' / 'm6').mkdir(parents=True)
        result = self.invoke(RunResult(run_id='m6', status='completed'))
        self.assertEqual(result.exit_code, 1)
        self.assertIn('--resume continues it', result.output)
        self.patched['preflight_sbx'].assert_not_called()


if __name__ == '__main__':
    unittest.main()
