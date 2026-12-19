"""The command reads the pipeline from its repository, or from -c.

Run: python -m unittest tests.test_runner_pipeline_in_repo_cli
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
from sbx_omnigent.runner.pipeline_source import PipelineSource
from sbx_omnigent.runner.run import RunResult

_SERVER = 'http://127.0.0.1:6767'
_REPO = 'https://github.com/o/r'
_SOURCE = PipelineSource(
    repo=_REPO, path='omnigent/pipeline.yaml', branch='main', commit='a' * 40
)


class _CommandCase(unittest.TestCase):
    """The command, with everything past its options faked."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.config_file = self.root / 'pipeline.yaml'
        self.config_file.write_text('name: app\n')
        self.events: list[str] = []
        self.loaded = mock.Mock(name='config', turn_timeout=None, stages=())
        self.loaded.name = 'app'
        self.loaded.base_branch = None
        self.loaded.repo = _REPO
        self.found = mock.Mock(
            name='found', config=self.loaded, source=_SOURCE
        )
        self.found.release.side_effect = lambda: self.events.append('release')
        self.read = mock.Mock(return_value=self.found)
        self.resumed = mock.Mock(return_value=self.found)

    def invoke(self, *args: str, run_id: str | None = 'm6') -> Result:
        runner = mock.Mock(name='runner')
        runner.run.return_value = RunResult(run_id='m6', status='completed')
        manager = mock.Mock(name='mirrors')
        manager.ensure_canonical.return_value = '/mirrors/r.git'
        replaced: dict[str, mock.Mock] = {
            'load_pipeline': mock.Mock(return_value=self.loaded),
            'read_pipeline': self.read,
            'read_resumed': self.resumed,
            'refuse_other_pipeline': mock.Mock(),
            'reclaim_for_resume': mock.Mock(),
            '_resume_worktree_count': mock.Mock(return_value=0),
            'WorktreeManager': mock.Mock(return_value=manager),
            'session_client': mock.Mock(),
            'preflight_sbx': mock.Mock(),
            'resolve_publish_token': mock.Mock(),
            'read_operator_egress': mock.Mock(return_value=None),
            'preflight_egress': mock.Mock(),
            'preflight_disk': mock.Mock(),
            'preflight_codex_auth': mock.Mock(),
            'preflight_codex_login': mock.Mock(),
            'ensure_pipeline_image': mock.Mock(),
            'install_agents': mock.Mock(
                side_effect=lambda *a: self.events.append('install') or {}
            ),
            'PipelineRunner': mock.Mock(return_value=runner),
            'agy': mock.Mock(),
            '_worktree_manager': mock.Mock(),
        }
        with contextlib.ExitStack() as stack:
            self.patched = {
                name: stack.enter_context(mock.patch.object(cli, name, new))
                for name, new in replaced.items()
            }
            return CliRunner().invoke(cli.main, [
                '--server', _SERVER,
                '--canonical-root', str(self.root),
                '--worktree-root', str(self.root),
                *(['--run-id', run_id] if run_id else []),
                '--skip-agy-check', *args,
            ])

    def from_repo(self, *args: str, run_id: str | None = 'm6') -> Result:
        return self.invoke(
            '--pipeline-in-repo', 'omnigent/pipeline.yaml',
            '--publish-repo', _REPO, *args, run_id=run_id,
        )


class TestFromTheRepository(_CommandCase):
    def test_it_is_read_from_the_fetched_mirror(self) -> None:
        result = self.from_repo()
        self.assertEqual(result.exit_code, 0, result.output)
        self.patched['read_pipeline'].assert_called_once_with(
            '/mirrors/r.git', _REPO, 'omnigent/pipeline.yaml'
        )

    def test_the_run_builds_on_the_commit_read(self) -> None:
        self.from_repo()
        self.assertEqual(
            self.patched['PipelineRunner'].call_args.kwargs[
                'pipeline_source'
            ],
            _SOURCE,
        )

    def test_its_folder_is_released_once_the_agents_are_installed(
        self,
    ) -> None:
        self.from_repo()
        self.assertEqual(self.events, ['install', 'release'])

    def test_a_refused_pipeline_stops_before_sbx(self) -> None:
        self.read.side_effect = click.ClickException('refused')
        result = self.from_repo()
        self.assertEqual(
            (result.exit_code, 'refused' in result.output),
            (1, True),
            result.output,
        )
        self.patched['preflight_sbx'].assert_not_called()


class TestAResume(_CommandCase):
    def test_it_is_read_where_the_run_started(self) -> None:
        result = self.from_repo('--resume')
        self.assertEqual(result.exit_code, 0, result.output)
        self.patched['read_resumed'].assert_called_once_with(
            '/mirrors/r.git', str(self.root), 'm6', _REPO,
            'omnigent/pipeline.yaml',
        )

    def test_it_is_not_read_at_the_branchs_commit_now(self) -> None:
        self.from_repo('--resume')
        self.patched['read_pipeline'].assert_not_called()

    def test_the_runner_resumes_it(self) -> None:
        self.from_repo('--resume')
        self.assertTrue(
            self.patched['PipelineRunner'].call_args.kwargs['resume']
        )

    def test_a_run_not_found_stops_before_sbx(self) -> None:
        self.resumed.side_effect = click.ClickException('no run')
        result = self.from_repo('--resume')
        self.assertEqual(result.exit_code, 1, result.output)
        self.patched['preflight_sbx'].assert_not_called()


class TestFromAFile(_CommandCase):
    def test_c_loads_it_and_pins_nothing(self) -> None:
        result = self.invoke('-c', str(self.config_file))
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(
            (
                self.patched['read_pipeline'].called,
                self.patched['PipelineRunner'].call_args.kwargs[
                    'pipeline_source'
                ],
            ),
            (False, None),
        )


class TestTheChoice(_CommandCase):
    def usage(self, *args: str) -> str:
        result = self.invoke(*args)
        self.assertEqual(result.exit_code, 2, result.output)
        self.patched['read_pipeline'].assert_not_called()
        return result.output

    def test_one_of_them_is_needed(self) -> None:
        self.assertIn('one of them', self.usage())

    def test_both_are_refused(self) -> None:
        self.assertIn('one of them', self.usage(
            '-c', str(self.config_file),
            '--pipeline-in-repo', 'omnigent/pipeline.yaml',
        ))

    def test_the_repository_is_needed(self) -> None:
        self.assertIn('--publish-repo', self.usage(
            '--pipeline-in-repo', 'omnigent/pipeline.yaml',
        ))

    def test_a_resume_needs_the_run_id(self) -> None:
        result = self.from_repo('--resume', run_id=None)
        self.assertEqual(
            (result.exit_code, '--run-id' in result.output),
            (2, True),
            result.output,
        )
        self.patched['read_resumed'].assert_not_called()

    def test_a_path_outside_the_repository_is_refused(self) -> None:
        self.assertIn('inside the', self.usage(
            '--pipeline-in-repo', '../pipeline.yaml',
            '--publish-repo', _REPO,
        ))


if __name__ == '__main__':
    unittest.main()
