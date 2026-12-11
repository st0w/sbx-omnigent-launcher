"""The runner reading its agents' VMs through the run's reads."""

from __future__ import annotations

import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import click

from sbx_omnigent import guest_log, harness_versions, pane
from sbx_omnigent.pipeline.load import load_pipeline
from sbx_omnigent.pipeline.model import PipelineAgent
from sbx_omnigent.runner.captures import TurnCapture
from sbx_omnigent.runner.context import RunContext
from sbx_omnigent.runner.failure_notes import FailureNotes
from sbx_omnigent.runner.harness_record import HarnessRecord
from sbx_omnigent.runner.run import PipelineRunner
from sbx_omnigent.runner.session_driver import SessionDriver
from sbx_omnigent.runner.session_registry import SessionRegistry
from sbx_omnigent.sbx_access.access import DirectAccess
from sbx_omnigent.sbx_access.client import ServiceAccess
from sbx_omnigent.sbx_access.vm_reads import LocalReads
from sbx_omnigent.swarm_session import SwarmTurnResult


class _Reads:
    """The run's reads, faked: each VM shows a pane and a 401."""

    def __init__(self) -> None:
        self.made: list[tuple[str, str]] = []

    def pane(self, sandbox: str) -> str | None:
        self.made.append(('pane', sandbox))
        return f'the screen of {sandbox}'

    def versions(self, sandbox: str) -> dict[str, str]:
        self.made.append(('versions', sandbox))
        return {'claude': '9.9.9'}

    def auth_failure(self, sandbox: str) -> str | None:
        self.made.append(('auth-failure', sandbox))
        return '401 unauthorized'


class _ReadsTest(unittest.TestCase):
    def setUp(self) -> None:
        echo = mock.patch.object(click, 'echo')
        echo.start()
        self.addCleanup(echo.stop)
        # Nothing may reach sbx itself: every read goes through _Reads.
        for module, name in (
            (pane, 'capture_pane'),
            (harness_versions, 'read_versions'),
            (guest_log, 'read_runner_log'),
        ):
            patched = mock.patch.object(
                module, name, side_effect=AssertionError('ran sbx')
            )
            patched.start()
            self.addCleanup(patched.stop)
        self.reads = _Reads()
        self.sessions = mock.Mock()
        self.sessions.session_host_id.return_value = 'host-1'
        self.sessions.host_name.return_value = 'managed-1'
        self.sessions.read_transcript.return_value = []
        self.written: dict[str, str] = {}
        self.wt = mock.Mock()
        self.wt.write_run_artifact.side_effect = (
            lambda run, path, text: self.written.__setitem__(path, text)
            or True
        )
        self.registry = SessionRegistry()
        agent = mock.Mock(spec=PipelineAgent)
        agent.harness = 'claude-native'
        agent.model = None
        agent.effort = None
        self.registry.register('s1', label='build', agent=agent,
                               worktree='/w/build')
        self.ctx = RunContext(
            config=mock.Mock(), worktrees=self.wt, sessions=self.sessions,
            run_id='r1', nodes={}, stage_by_id={}, lock=threading.RLock(),
            max_rounds=3, vm_reads=self.reads,
        )
        self.harness = HarnessRecord(
            self.ctx, registry=self.registry, save_state=lambda: None
        )


class TestEachRead(_ReadsTest):
    def test_a_failed_turns_pane_and_versions(self) -> None:
        capture = TurnCapture(
            self.ctx, registry=self.registry, harness=self.harness
        )
        capture.turn('s1', 'did not finish', with_pane=True)
        self.assertEqual(
            self.reads.made,
            [('versions', 'managed-1'), ('pane', 'managed-1')],
        )
        self.assertIn('the screen of managed-1', self.written[
            'turns/build.pane.txt'
        ])

    def test_the_versions_after_a_first_turn(self) -> None:
        self.harness.record_first_turn('s1')
        self.assertEqual(self.reads.made, [('versions', 'managed-1')])
        self.assertEqual(
            self.harness.recorded['build']['versions'], {'claude': '9.9.9'}
        )

    def test_the_failure_a_runner_log_shows(self) -> None:
        notes = FailureNotes(self.ctx, registry=self.registry, keep=False)
        note = notes.auth('s1', None, None)
        self.assertIn('"401 unauthorized"', note)
        self.assertEqual(self.reads.made, [('auth-failure', 'managed-1')])

    def test_the_launch_read_back_after_a_first_turn(self) -> None:
        self.sessions.create.return_value = 's1'
        self.sessions.read_items.return_value = []
        self.sessions.get_status.return_value = {}
        self.sessions.send_and_wait.return_value = SwarmTurnResult(
            'idle', None, 'Done.',
        )
        config = mock.Mock()
        config.name = 'app'
        driver = SessionDriver(
            RunContext(
                config=config, worktrees=self.wt, sessions=self.sessions,
                run_id='r1', nodes={}, stage_by_id={},
                lock=threading.RLock(), max_rounds=3, vm_reads=self.reads,
            ),
            registry=self.registry,
            harness=self.harness,
            capture=TurnCapture(
                self.ctx, registry=self.registry, harness=self.harness
            ),
            notes=FailureNotes(self.ctx, registry=self.registry, keep=False),
            agent_ids={'build': 'ag-build'},
            turn_timeout=600.0,
            swap_age_s=lambda: 60.0,
            interrupted=threading.Event(),
            save_state=lambda: None,
        )
        driver.drive('s1', 'Build it.')
        self.assertIn(('pane', 'managed-1'), self.reads.made)


_PIPELINE = """\
name: app
repo: /nonexistent/repo
agents:
  build: {template: coder, model: claude-sonnet-5}
stages:
  - {id: build, run: build, write: true}
"""


class TestWhereTheRunsReadsComeFrom(unittest.TestCase):
    def runner(self, access: object) -> PipelineRunner:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'pipeline.yaml'
            path.write_text(_PIPELINE, encoding='utf-8')
            config = load_pipeline(path)
        return PipelineRunner(
            config, session_client=mock.Mock(),
            worktree_manager=mock.Mock(), run_id='r1',
            agent_ids={'build': 'ag-build'}, swap_age_s=lambda: 0.0,
            access=access,
        )

    def test_through_the_service_the_service_reads(self) -> None:
        access = ServiceAccess('/nonexistent/sbx.sock')
        runner = self.runner(access)
        self.assertIs(runner._ctx.vm_reads, access.vm_reads())

    def test_a_runner_that_runs_sbx_reads_itself(self) -> None:
        runner = self.runner(DirectAccess('/nonexistent/root'))
        self.assertIsInstance(runner._ctx.vm_reads, LocalReads)

    def test_a_runner_built_without_an_access_reads_itself(self) -> None:
        self.assertIsInstance(self.runner(None)._ctx.vm_reads, LocalReads)


if __name__ == '__main__':
    unittest.main()
