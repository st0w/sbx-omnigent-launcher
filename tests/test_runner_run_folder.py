"""Where a run's folder lives: under its pipeline's name.

Run: python -m unittest tests.test_runner_run_folder
"""

from __future__ import annotations

import contextlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import click
from click.testing import CliRunner, Result

from sbx_omnigent.runner import cli
from sbx_omnigent.runner.run_folder import RUNS_DIR, runs_root

_SERVER = 'http://127.0.0.1:6767'


class TestRunsRoot(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.said: list[str] = []

    def folder(self, run_id: str = 'm6', *, resume: bool = False) -> str:
        return runs_root(
            str(self.root), 'app', run_id, resume=resume,
            echo=self.said.append,
        )

    def old_run(self, run_id: str) -> None:
        old = self.root / run_id
        old.mkdir()
        (old / 'state.json').write_text('{}')

    def test_a_run_sits_under_its_pipeline(self) -> None:
        self.assertEqual(self.folder(), str(self.root / RUNS_DIR / 'app'))

    def test_two_pipelines_keep_the_same_run_id_apart(self) -> None:
        other = runs_root(str(self.root), 'data', 'm6', resume=False)
        self.assertNotEqual(self.folder(), other)

    def test_a_resume_continues_an_old_layout_run_in_place(self) -> None:
        self.old_run('m6')
        self.assertEqual(self.folder(resume=True), str(self.root))
        self.assertIn('before runs were kept', self.said[0])

    def test_a_fresh_run_never_uses_the_old_layout(self) -> None:
        self.old_run('m6')
        self.assertEqual(self.folder(), str(self.root / RUNS_DIR / 'app'))

    def test_a_resume_prefers_the_new_layout_when_both_exist(self) -> None:
        self.old_run('m6')
        (self.root / RUNS_DIR / 'app' / 'm6').mkdir(parents=True)
        self.assertEqual(
            self.folder(resume=True), str(self.root / RUNS_DIR / 'app')
        )
        self.assertEqual(self.said, [])

    def test_an_old_folder_without_state_is_not_a_run(self) -> None:
        (self.root / 'm6').mkdir()
        self.assertEqual(
            self.folder(resume=True), str(self.root / RUNS_DIR / 'app')
        )

    def test_an_old_run_named_runs_is_refused(self) -> None:
        self.old_run(RUNS_DIR)
        with self.assertRaises(click.ClickException) as caught:
            self.folder()
        self.assertIn('state.json', caught.exception.message)

    def test_a_swarm_worktree_named_runs_is_refused(self) -> None:
        (self.root / RUNS_DIR / '.git').mkdir(parents=True)
        with self.assertRaises(click.ClickException) as caught:
            self.folder()
        self.assertIn('.git', caught.exception.message)

    def test_a_runs_folder_of_pipelines_is_accepted(self) -> None:
        (self.root / RUNS_DIR / 'data' / 'm1').mkdir(parents=True)
        self.assertEqual(self.folder(), str(self.root / RUNS_DIR / 'app'))

    def test_unsafe_names_are_refused(self) -> None:
        for pipeline_name, run_id in (
            ('../app', 'm6'), ('app', '../m6'), ('a/b', 'm6'),
            ('app', 'm 6'), ('', 'm6'), ('app', ''), ('..', 'm6'),
        ):
            with (
                self.subTest(pipeline=pipeline_name, run=run_id),
                self.assertRaises(click.ClickException),
            ):
                runs_root(
                    str(self.root), pipeline_name, run_id, resume=False
                )

    def test_nothing_is_created(self) -> None:
        self.folder()
        self.assertEqual(os.listdir(self.root), [])

    def test_a_fresh_run_whose_folder_exists_is_refused(self) -> None:
        # In seconds, before any preflight, and before its status
        # record could say a run that never started had failed.
        (self.root / RUNS_DIR / 'app' / 'm6').mkdir(parents=True)
        with self.assertRaises(click.ClickException) as caught:
            self.folder()
        self.assertIn('--resume continues it', caught.exception.message)

    def test_a_run_id_naming_a_status_record_is_refused(self) -> None:
        # Its folder would be another run's status record.
        for run_id, suffix in (
            ('m6.status.json', '.status.json'),
            ('m6.status.json.tmp', '.status.json'),
            ('m6.approval.json', '.approval.json'),
            ('m6.plan.md', '.plan.md'),
        ):
            with (
                self.subTest(run=run_id),
                self.assertRaises(click.ClickException) as caught,
            ):
                self.folder(run_id)
            self.assertIn(suffix, caught.exception.message)

    def test_a_run_id_with_a_dot_is_still_allowed(self) -> None:
        self.assertEqual(
            self.folder('m6.1'), str(self.root / RUNS_DIR / 'app')
        )



class TestCommand(unittest.TestCase):
    """The runner's worktree manager works in the pipeline's folder."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.config = self.root / 'pipeline.yaml'
        self.config.write_text('name: app\n')

    def invoke(self, *args: str) -> Result:
        loaded = mock.Mock(name='config')
        loaded.name = 'app'
        loaded.base_branch = 'main'
        manager = mock.Mock(name='manager')
        manager.read_run_state.return_value = {'pipeline': 'app'}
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
                '--canonical-root', str(self.root),
                '--worktree-root', str(self.root),
                '--run-id', 'm6', '--skip-disk-check', '--skip-agy-check',
                *args,
            ])

    def driven_root(self) -> str:
        return self.patched['_drive'].call_args.kwargs['worktree_root']

    def test_a_fresh_run_works_in_the_pipelines_folder(self) -> None:
        result = self.invoke()
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(self.driven_root(), str(self.root / RUNS_DIR / 'app'))

    def test_a_resume_reclaims_and_runs_in_the_same_folder(self) -> None:
        result = self.invoke('--resume')
        self.assertEqual(result.exit_code, 0, result.output)
        folder = str(self.root / RUNS_DIR / 'app')
        made = self.patched['WorktreeManager'].call_args.kwargs
        reclaim = self.patched['reclaim_for_resume'].call_args.kwargs
        self.assertEqual(
            (made['worktree_root'], reclaim['worktree_root']),
            (folder, folder),
        )
        self.assertEqual(self.driven_root(), folder)

    def test_an_old_run_resumes_where_it_was_started(self) -> None:
        (self.root / 'm6').mkdir()
        (self.root / 'm6' / 'state.json').write_text('{}')
        result = self.invoke('--resume')
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(self.driven_root(), str(self.root))

    def test_what_the_server_publishes_is_read_from_the_root(self) -> None:
        self.invoke()
        read = self.patched['read_operator_egress'].call_args.args
        self.assertEqual(read[1], str(self.root))


if __name__ == '__main__':
    unittest.main()
