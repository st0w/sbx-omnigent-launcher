"""A new run builds on its pipeline's commit, and records it.

Run: python -m unittest tests.test_runner_pinned_base
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from sbx_omnigent.pipeline.load import load_pipeline
from sbx_omnigent.runner.run import PipelineRunner, RunResult

_PIPELINE = """\
name: app
repo: https://github.com/o/r
task: |
  add parse_ports
agents:
  plan: {template: planner}
  build: {template: coder}
stages:
  - {id: plan, run: plan}
  - {id: build, run: build, write: true, needs: [plan]}
"""


class TestTheRunsClone(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / 'pipeline.yaml'
        path.write_text(_PIPELINE, encoding='utf-8')
        self.config = load_pipeline(path)
        self.wt = mock.Mock(name='worktrees')
        self.wt.create_run.return_value = '/runs/r1/repo'
        self.wt.read_run_state.return_value = {'version': 1}
        self.source = mock.Mock(name='source')
        echo = mock.patch('click.echo')
        echo.start()
        self.addCleanup(echo.stop)

    def run_it(
        self, *, resume: bool = False, source: mock.Mock | None = None
    ) -> None:
        runner = PipelineRunner(
            self.config, session_client=mock.Mock(),
            worktree_manager=self.wt, run_id='r1',
            agent_ids={'plan': 'ag-plan', 'build': 'ag-build'},
            resume=resume, swap_age_s=lambda: 0.0, pipeline_source=source,
        )
        done = RunResult(run_id='r1', status='completed')
        with mock.patch.object(
            runner, '_drive_to_completion', return_value=done
        ):
            runner.run()

    def test_a_new_run_pins_its_clone_and_records_where(self) -> None:
        self.run_it(source=self.source)
        self.source.start.assert_called_once_with(
            '/runs/r1/repo', self.wt, 'r1'
        )

    def test_a_resumed_run_keeps_its_clone_and_record(self) -> None:
        self.run_it(resume=True, source=self.source)
        self.source.start.assert_not_called()

    def test_without_a_pin_the_clone_is_left_as_fetched(self) -> None:
        self.run_it()
        self.wt.create_run.assert_called_once()


if __name__ == '__main__':
    unittest.main()
