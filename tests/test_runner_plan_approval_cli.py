"""The command picks how a plan is approved: typed, digest or GitHub.

Run: python -m unittest tests.test_runner_plan_approval_cli
"""

from __future__ import annotations

import contextlib
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from click.testing import CliRunner, Result

from sbx_omnigent.pipeline.load import load_pipeline
from sbx_omnigent.runner import cli
from sbx_omnigent.runner.plan_approval.digest import (
    DigestApproval,
    approval_source,
)
from sbx_omnigent.runner.run import PipelineRunner, RunResult
from sbx_omnigent.runner.status import RunStatus
from sbx_omnigent.swarm_session import PlanDecision

_SERVER = 'http://127.0.0.1:6767'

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


class TestApprovalSource(unittest.TestCase):
    def setUp(self) -> None:
        self.status = RunStatus(None, run_id='m6', pipeline='app')

    def test_digest_waits_for_a_record(self) -> None:
        source = approval_source(
            'digest', mock.Mock(), status=self.status, runs='/r',
            run_id='m6',
        )
        self.assertIsInstance(source, DigestApproval)

    def test_session_keeps_the_runners_default(self) -> None:
        self.assertIsNone(approval_source(
            'session', mock.Mock(), status=self.status, runs='/r',
            run_id='m6',
        ))


class TestTheRunnerWaitsOnIt(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / 'pipeline.yaml'
        path.write_text(_PIPELINE, encoding='utf-8')
        self.sessions = mock.Mock(name='sessions')
        self.status = RunStatus(None, run_id='r1', pipeline='app')
        self.source = mock.Mock(name='source')
        self.seen: list[object] = []

        def wait(session: str, phrases: tuple[str, ...]) -> PlanDecision:
            self.seen.append(self.status.record['awaiting_approval'])
            return PlanDecision(plan='THE PLAN', phrase='APPROVED')

        self.source.wait.side_effect = wait
        self.runner = PipelineRunner(
            load_pipeline(path), session_client=self.sessions,
            worktree_manager=mock.Mock(), run_id='r1',
            agent_ids={'plan': 'ag-plan', 'build': 'ag-build'},
            swap_age_s=lambda: 0.0, status=self.status,
            approval=self.source,
        )

    def test_the_plan_gate_waits_on_the_source_given(self) -> None:
        decision = self.runner._plan._source.wait('s-plan', ('APPROVED',))
        self.assertEqual(decision.plan, 'THE PLAN')
        self.sessions.wait_for_plan_decision.assert_not_called()

    def test_the_wait_is_still_recorded(self) -> None:
        self.runner._plan._source.wait('s-plan', ('APPROVED',))
        self.assertEqual(self.seen, [True])


class _CommandCase(unittest.TestCase):
    """The command, with everything past its options faked."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.config = self.root / 'pipeline.yaml'
        self.config.write_text(_PIPELINE, encoding='utf-8')
        self.pipeline = load_pipeline(self.config)

    def invoke(self, *args: str, token_user: str = '2002\n') -> Result:
        loaded = mock.Mock(
            name='config', turn_timeout=None,
            stages=self.pipeline.stages, agents=self.pipeline.agents,
        )
        loaded.name = 'app'
        loaded.base_branch = 'main'
        loaded.repo = 'https://github.com/o/r'
        self.manager = mock.Mock(name='manager')
        self.manager.run_publish.return_value = token_user
        runner = mock.Mock(name='runner')
        runner.run.return_value = RunResult(run_id='m6', status='completed')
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
            '_worktree_manager': mock.Mock(return_value=self.manager),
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
                '--run-id', 'm6', '--skip-agy-check', *args,
            ])

    def approval(self) -> object:
        return self.patched['PipelineRunner'].call_args.kwargs['approval']


class TestTheOption(_CommandCase):
    def test_by_default_the_phrase_typed_in_the_session_counts(
        self,
    ) -> None:
        result = self.invoke()
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIsNone(self.approval())

    def test_digest_takes_approval_from_a_record(self) -> None:
        result = self.invoke('--plan-approval', 'digest')
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIsInstance(self.approval(), DigestApproval)

    def test_another_mode_is_refused(self) -> None:
        result = self.invoke('--plan-approval', 'typed')
        self.assertEqual(result.exit_code, 2, result.output)

    def test_digest_with_no_plan_approval_at_all_is_refused(self) -> None:
        result = self.invoke(
            '--plan-approval', 'digest', '--no-interactive-plan'
        )
        self.assertEqual(result.exit_code, 2, result.output)
        self.assertIn('--no-interactive-plan', result.output)
        self.patched['preflight_sbx'].assert_not_called()


class TestGitHubApproval(_CommandCase):
    """--plan-approval github: a review by --plan-approver."""

    def gate(self) -> object:
        return self.patched['PipelineRunner'].call_args.kwargs['final_gate']

    def test_it_puts_a_github_gate_after_the_session(self) -> None:
        result = self.invoke(
            '--plan-approval', 'github', '--plan-approver', '1001'
        )
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(
            (type(self.gate()).__name__, self.approval()),
            ('GitHubGate', None),
        )

    def test_other_modes_have_no_gate(self) -> None:
        for args in ((), ('--plan-approval', 'digest')):
            with self.subTest(args=args):
                self.assertEqual(self.invoke(*args).exit_code, 0)
                self.assertIsNone(self.gate())

    def test_it_asks_whose_the_publish_token_is(self) -> None:
        self.invoke('--plan-approval', 'github', '--plan-approver', '1001')
        self.manager.run_publish.assert_any_call(
            ['gh', 'api', 'user', '--jq', '.id']
        )

    def test_the_approvers_own_token_refuses_before_sbx(self) -> None:
        result = self.invoke(
            '--plan-approval', 'github', '--plan-approver', '1001',
            token_user='1001\n',
        )
        self.assertEqual(result.exit_code, 1, result.output)
        self.assertIn('acts as the plan approver', result.output)
        self.patched['preflight_sbx'].assert_not_called()

    def test_it_needs_an_approver(self) -> None:
        result = self.invoke('--plan-approval', 'github')
        self.assertEqual(result.exit_code, 2, result.output)
        self.assertIn('--plan-approver', result.output)

    def test_an_approver_needs_github_approval(self) -> None:
        result = self.invoke('--plan-approver', '1001')
        self.assertEqual(result.exit_code, 2, result.output)

    def test_an_approver_is_a_positive_id(self) -> None:
        for bad in ('0', '-5', 'someone'):
            with self.subTest(bad=bad):
                result = self.invoke(
                    '--plan-approval', 'github', '--plan-approver', bad
                )
                self.assertEqual(result.exit_code, 2, result.output)

    def test_no_plan_approval_at_all_is_refused(self) -> None:
        result = self.invoke(
            '--plan-approval', 'github', '--plan-approver', '1001',
            '--no-interactive-plan',
        )
        self.assertEqual(result.exit_code, 2, result.output)

    def test_a_pipeline_with_no_planner_refuses_before_sbx(
        self,
    ) -> None:
        self.config.write_text(
            _PIPELINE.split('stages:')[0]
            + 'stages:\n  - {id: build, run: build, write: true}\n',
            encoding='utf-8',
        )
        self.pipeline = load_pipeline(self.config)
        result = self.invoke(
            '--plan-approval', 'github', '--plan-approver', '1001'
        )
        self.assertEqual(result.exit_code, 1, result.output)
        self.assertIn('no planner stage', result.output)
        self.patched['preflight_sbx'].assert_not_called()

    def test_a_repo_not_on_github_is_refused(self) -> None:
        result = self.invoke(
            '--plan-approval', 'github', '--plan-approver', '1001',
            '--publish-repo', '/srv/git/app.git',
        )
        self.assertEqual(result.exit_code, 1, result.output)
        self.patched['preflight_sbx'].assert_not_called()


if __name__ == '__main__':
    unittest.main()
