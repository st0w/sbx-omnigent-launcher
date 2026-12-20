"""
``deploy/host/start-campaign.sh``: a run an agent starts, fresh, from
GitHub, approved on GitHub.

Runs a copy of the real script under ``/bin/sh``, beside a fake
``scripts/run-runner.sh`` that records what it was given, so nothing
here starts the runner. Run from the repository root.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from sbx_omnigent.runner.status import RECORD_SUFFIXES

_SCRIPT = Path('deploy/host/start-campaign.sh')

_FAKE_RUNNER = (
    '#!/bin/sh\n'
    'printf \'%s\\n\' "$@" > "$OMNI_TEST_ARGV"\n'
)


class _StartTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        top = Path(tmp.name)
        (top / 'deploy' / 'host').mkdir(parents=True)
        (top / 'scripts').mkdir()
        self.script = top / _SCRIPT
        shutil.copy(_SCRIPT, self.script)
        (top / 'scripts' / 'run-runner.sh').write_text(_FAKE_RUNNER)
        self.run_root = top / 'runs-demo'
        (self.run_root / 'runs').mkdir(parents=True)
        self.argv_file = top / 'argv'
        self.env = {
            'PATH': os.environ.get('PATH', '/usr/bin:/bin'),
            'OMNI_TEST_ARGV': str(self.argv_file),
            'OMNI_PIPELINE_IN_REPO': 'omnigent/pipeline.yaml',
            'OMNI_PLAN_APPROVAL': 'github',
            'OMNI_PLAN_APPROVER': '12345',
            'OMNI_SBX_RUN_ROOT': str(self.run_root),
        }

    def start(
        self, *args: str, **env: str | None
    ) -> subprocess.CompletedProcess[str]:
        """
        Run the script with *args*, changing the environment by *env*.

        :param args: The script's arguments.
        :param env: Settings to change; ``None`` removes one.
        :returns: The finished script.
        """
        merged = dict(self.env)
        for name, value in env.items():
            if value is None:
                merged.pop(name, None)
            else:
                merged[name] = value
        return subprocess.run(
            ['/bin/sh', str(self.script), *args],
            env=merged, capture_output=True, text=True, check=False,
            timeout=30,
        )

    def refused(
        self, result: subprocess.CompletedProcess[str], words: str
    ) -> None:
        """Assert *result* was refused with *words*, before the run."""
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn(words, result.stderr)
        self.assertFalse(self.argv_file.exists())


class TestAFreshRun(_StartTest):
    def test_the_runner_is_given_the_run_id_alone(self) -> None:
        result = self.start('m6-1')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            self.argv_file.read_text().splitlines(), ['--run-id', 'm6-1']
        )

    def test_another_runs_folder_does_not_stop_it(self) -> None:
        (self.run_root / 'runs' / 'demo' / 'm6-1').mkdir(parents=True)
        result = self.start('m6-2')
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_check_passes_and_starts_nothing(self) -> None:
        result = self.start('--check', 'm6-1')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.argv_file.exists())

    def test_a_check_refuses_what_a_start_refuses(self) -> None:
        (self.run_root / 'runs' / 'demo' / 'm6-1').mkdir(parents=True)
        self.refused(self.start('--check', 'm6-1'), 'started already')
        self.refused(
            self.start('--check', 'm6-2', OMNI_PLAN_APPROVAL='session'),
            'OMNI_PLAN_APPROVAL=github',
        )

    def test_a_run_id_of_64_characters_passes(self) -> None:
        result = self.start('a' * 64)
        self.assertEqual(result.returncode, 0, result.stderr)


class TestARunThereAlready(_StartTest):
    def test_is_refused_under_any_pipeline(self) -> None:
        for pipeline in ('demo', 'other'):
            with self.subTest(pipeline=pipeline):
                run = self.run_root / 'runs' / pipeline / 'm6-1'
                run.mkdir(parents=True)
                self.refused(self.start('m6-1'), 'started already')
                run.rmdir()

    def test_is_refused_as_a_file_or_a_dangling_link(self) -> None:
        pipeline = self.run_root / 'runs' / 'demo'
        pipeline.mkdir()
        (pipeline / 'm6-1').write_text('')
        self.refused(self.start('m6-1'), 'started already')
        (pipeline / 'm6-2').symlink_to(pipeline / 'gone')
        self.refused(self.start('m6-2'), 'started already')

    def test_is_refused_by_a_finished_runs_records(self) -> None:
        pipeline = self.run_root / 'runs' / 'demo'
        pipeline.mkdir()
        for suffix in RECORD_SUFFIXES:
            with self.subTest(suffix=suffix):
                record = pipeline / f'm6-1{suffix}'
                record.write_text('{}')
                self.refused(self.start('m6-1'), 'started already')
                self.refused(self.start('--check', 'm6-1'), 'started already')
                record.unlink()

    def test_another_runs_records_do_not_stop_it(self) -> None:
        pipeline = self.run_root / 'runs' / 'demo'
        pipeline.mkdir()
        for suffix in RECORD_SUFFIXES:
            (pipeline / f'm6-10{suffix}').write_text('{}')
        result = self.start('m6-1')
        self.assertEqual(result.returncode, 0, result.stderr)


class TestTheRunId(_StartTest):
    def test_one_and_only_one_is_taken(self) -> None:
        for args in (
            (), ('m6-1', 'm6-2'), ('--run-id', 'm6-1'),
            ('--check', 'm6-1', 'm6-2'), ('m6-1', '--check'),
        ):
            with self.subTest(args=args):
                self.refused(self.start(*args), 'usage')

    def test_one_the_runner_would_refuse_is_refused(self) -> None:
        for run_id in (
            '', '-x', '.x', 'a/b', '../x', 'a b', 'm6\\x2d1', '*', 'm6?',
            'a:b', 'a@b', 'm6\n', '--check',
        ):
            with self.subTest(run_id=run_id):
                self.refused(self.start(run_id), 'not a run id')

    def test_one_named_as_a_runs_record_is_refused(self) -> None:
        for suffix in RECORD_SUFFIXES:
            with self.subTest(suffix=suffix):
                self.refused(
                    self.start(f'm6-1{suffix}'), 'record kept beside a run'
                )

    def test_one_over_64_characters_is_refused(self) -> None:
        self.refused(self.start('a' * 65), 'at most 64')


class TestTheSettings(_StartTest):
    def test_a_pipeline_file_on_this_host_is_refused(self) -> None:
        self.refused(
            self.start('m6-1', OMNI_PIPELINE='/repos/demo/pipeline.yaml'),
            'not OMNI_PIPELINE',
        )

    def test_without_the_pipeline_in_the_repo_it_is_refused(self) -> None:
        for value in (None, ''):
            with self.subTest(value=value):
                self.refused(
                    self.start('m6-1', OMNI_PIPELINE_IN_REPO=value),
                    'OMNI_PIPELINE_IN_REPO',
                )

    def test_any_approval_but_github_is_refused(self) -> None:
        for value in (None, '', 'session', 'digest', 'GitHub', 'github '):
            with self.subTest(value=value):
                self.refused(
                    self.start('m6-1', OMNI_PLAN_APPROVAL=value),
                    'OMNI_PLAN_APPROVAL=github',
                )

    def test_an_approver_that_is_not_a_user_id_is_refused(self) -> None:
        for value in (None, '', 'octocat', '-1', '1a', ' 1'):
            with self.subTest(value=value):
                self.refused(
                    self.start('m6-1', OMNI_PLAN_APPROVER=value),
                    'OMNI_PLAN_APPROVER',
                )

    def test_a_run_root_is_needed(self) -> None:
        for value in (None, '', 'runs-demo'):
            with self.subTest(value=value):
                self.refused(
                    self.start('m6-1', OMNI_SBX_RUN_ROOT=value),
                    'OMNI_SBX_RUN_ROOT',
                )


if __name__ == '__main__':
    unittest.main()
