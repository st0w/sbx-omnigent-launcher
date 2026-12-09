"""A resume refuses a run that another pipeline started.

Run: python -m unittest tests.test_runner_resume_owner
"""

from __future__ import annotations

import contextlib
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import click
from click.testing import CliRunner, Result

from sbx_omnigent.runner import cli
from sbx_omnigent.runner.resume import refuse_other_pipeline

_SERVER = 'http://127.0.0.1:6767'


class TestRefuseOtherPipeline(unittest.TestCase):
    def test_the_same_pipeline_may_resume(self) -> None:
        refuse_other_pipeline({'pipeline': 'app'}, 'm6', 'app')

    def test_no_state_is_left_to_the_runner(self) -> None:
        refuse_other_pipeline(None, 'm6', 'app')

    def test_another_pipelines_run_is_refused(self) -> None:
        with self.assertRaises(click.ClickException) as caught:
            refuse_other_pipeline({'pipeline': 'data'}, 'm6', 'app')
        message = caught.exception.message
        for part in ("'m6'", "'data'", "'app'", '--run-id'):
            with self.subTest(part=part):
                self.assertIn(part, message)

    def test_a_state_naming_no_pipeline_is_refused(self) -> None:
        for state in (
            {}, {'pipeline': ''}, {'pipeline': None}, {'pipeline': 7},
            {'pipeline': ['app']},
        ):
            with (
                self.subTest(state=state),
                self.assertRaises(click.ClickException),
            ):
                refuse_other_pipeline(state, 'm6', 'app')


class TestResumeCommand(unittest.TestCase):
    """The check runs before the reclaim that disposes VMs."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.config = self.tmp / 'pipeline.yaml'
        self.config.write_text('name: app\n')

    def resume(self, state: dict | None) -> Result:
        loaded = mock.Mock(name='config')
        loaded.name = 'app'
        loaded.base_branch = 'main'
        manager = mock.Mock(name='manager')
        manager.read_run_state.return_value = state
        replaced: dict[str, mock.Mock] = {
            'load_pipeline': mock.Mock(return_value=loaded),
            'preflight_sbx': mock.Mock(),
            'resolve_publish_token': mock.Mock(),
            'read_operator_egress': mock.Mock(return_value=None),
            'preflight_egress': mock.Mock(),
            'WorktreeManager': mock.Mock(return_value=manager),
            'reclaim_for_resume': mock.Mock(),
            '_resume_worktree_count': mock.Mock(return_value=0),
            'preflight_disk': mock.Mock(),
            'preflight_codex_auth': mock.Mock(),
            'preflight_codex_login': mock.Mock(),
            'ensure_pipeline_image': mock.Mock(),
            'install_agents': mock.Mock(return_value={}),
            '_drive': mock.Mock(),
            'agy': mock.Mock(),
        }
        with contextlib.ExitStack() as stack:
            self.patched = {
                name: stack.enter_context(mock.patch.object(cli, name, new))
                for name, new in replaced.items()
            }
            return CliRunner().invoke(cli.main, [
                '-c', str(self.config), '--server', _SERVER,
                '--canonical-root', str(self.tmp),
                '--worktree-root', str(self.tmp),
                '--run-id', 'm6', '--resume',
                '--skip-disk-check', '--skip-agy-check',
            ])

    def test_another_pipelines_run_is_left_alone(self) -> None:
        result = self.resume({'pipeline': 'data'})
        self.assertEqual(result.exit_code, 1, result.output)
        self.assertIn("names pipeline 'data'", result.output)
        self.patched['reclaim_for_resume'].assert_not_called()
        self.patched['_drive'].assert_not_called()

    def test_its_own_run_is_reclaimed_and_resumed(self) -> None:
        result = self.resume({'pipeline': 'app'})
        self.assertEqual(result.exit_code, 0, result.output)
        self.patched['reclaim_for_resume'].assert_called_once()
        self.patched['_drive'].assert_called_once()


if __name__ == '__main__':
    unittest.main()
