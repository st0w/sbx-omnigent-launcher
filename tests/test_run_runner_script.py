"""``scripts/run-runner.sh``: environment in, runner arguments out.

Runs the real script under ``/bin/sh`` with ``OMNI_LAUNCHER_PY``
pointing at a fake interpreter that records its arguments, so nothing
here starts the runner. Run from the repository root.
"""

from __future__ import annotations

import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

_SCRIPT = Path('scripts/run-runner.sh')

_FAKE_PYTHON = '#!/bin/sh\nprintf \'%s\\n\' "$@" > "$OMNI_TEST_ARGV"\n'


class _ScriptTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        python = self.tmp / 'python'
        python.write_text(_FAKE_PYTHON)
        python.chmod(stat.S_IRWXU)
        self.argv_file = self.tmp / 'argv'
        self.env = {
            'PATH': os.environ.get('PATH', '/usr/bin:/bin'),
            'OMNI_TEST_ARGV': str(self.argv_file),
            'OMNI_PIPELINE': '/repos/demo/omnigent/pipeline.live.yaml',
            'OMNI_PUBLISH_REPO': 'https://github.com/org/demo',
            'OMNI_LAUNCHER_PY': str(python),
            'OMNI_CANONICAL_ROOT': '/srv/canonical',
            'OMNI_WORKTREE_ROOT': '/srv/worktrees',
            'OMNI_SERVER': 'http://127.0.0.1:6767',
            'OMNI_LOGIN_HOME': '/var/lib/omni/runner-login',
            'OMNI_SHARE_WITH': 'alice',
            'PUBLISH_TOKEN_CMD': '/usr/bin/cat /etc/token',
        }

    def run_script(
        self, *args: str, **env: str | None
    ) -> subprocess.CompletedProcess[str]:
        merged = dict(self.env)
        for name, value in env.items():
            if value is None:
                merged.pop(name, None)
            else:
                merged[name] = value
        return subprocess.run(
            ['/bin/sh', str(_SCRIPT), *args],
            env=merged, capture_output=True, text=True, check=False,
            timeout=30,
        )

    def runner_argv(self) -> list[str]:
        return self.argv_file.read_text().splitlines()


class TestTheRunnerIsCalled(_ScriptTest):
    def test_each_setting_reaches_the_runner(self) -> None:
        result = self.run_script('--run-id', 'demo-1')
        self.assertEqual(result.returncode, 0, result.stderr)
        argv = self.runner_argv()
        for flag, value in (
            ('--server', 'http://127.0.0.1:6767'),
            ('--login-home', '/var/lib/omni/runner-login'),
            ('--share-with', 'alice'),
        ):
            with self.subTest(flag=flag):
                self.assertEqual(argv[argv.index(flag) + 1], value)

    def test_the_run_id_is_passed_on(self) -> None:
        self.run_script('--run-id', 'demo-1')
        self.assertEqual(self.runner_argv()[-2:], ['--run-id', 'demo-1'])


class TestARunRoot(_ScriptTest):
    def test_without_one_the_mirrors_go_where_they_did(self) -> None:
        result = self.run_script('--run-id', 'demo-1')
        self.assertEqual(result.returncode, 0, result.stderr)
        argv = self.runner_argv()
        self.assertEqual(
            argv[argv.index('--canonical-root') + 1], '/srv/canonical'
        )
        self.assertNotIn('--run-root', argv)

    def test_it_is_passed_on_and_the_mirrors_may_be_left_out(
        self,
    ) -> None:
        result = self.run_script(
            '--run-id', 'demo-1', OMNI_CANONICAL_ROOT=None,
            OMNI_SBX_RUN_ROOT='/srv/runs/demo',
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        argv = self.runner_argv()
        self.assertEqual(argv[argv.index('--run-root') + 1], '/srv/runs/demo')
        self.assertNotIn('--canonical-root', argv)

    def test_both_are_passed_on_when_both_are_set(self) -> None:
        result = self.run_script(
            '--run-id', 'demo-1',
            OMNI_CANONICAL_ROOT='/srv/runs/demo/mirrors',
            OMNI_SBX_RUN_ROOT='/srv/runs/demo',
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        argv = self.runner_argv()
        self.assertEqual(
            argv[argv.index('--canonical-root') + 1],
            '/srv/runs/demo/mirrors',
        )
        self.assertEqual(argv[argv.index('--run-root') + 1], '/srv/runs/demo')

    def test_neither_is_refused(self) -> None:
        for value in (None, ''):
            with self.subTest(value=value):
                result = self.run_script(
                    '--run-id', 'demo-1', OMNI_CANONICAL_ROOT=value,
                    OMNI_SBX_RUN_ROOT=value,
                )
                self.assertEqual(result.returncode, 2)
                self.assertIn('OMNI_SBX_RUN_ROOT', result.stderr)
                self.assertFalse(self.argv_file.exists())

    def test_a_relative_one_is_refused(self) -> None:
        for name, value in (
            ('OMNI_SBX_RUN_ROOT', 'runs/demo'),
            ('OMNI_CANONICAL_ROOT', 'canonical'),
        ):
            with self.subTest(name=name):
                env = {'OMNI_SBX_RUN_ROOT': '/srv/runs/demo', name: value}
                result = self.run_script('--run-id', 'demo-1', **env)
                self.assertEqual(result.returncode, 2)
                self.assertIn(f'{name} must be an absolute', result.stderr)
                self.assertFalse(self.argv_file.exists())

    def test_neither_can_be_overridden(self) -> None:
        for flag in ('--run-root', '--canonical-root'):
            with self.subTest(flag=flag):
                result = self.run_script('--run-id', 'demo-1', flag, '/')
                self.assertEqual(result.returncode, 2)
                self.assertIn(f"refusing '{flag}'", result.stderr)


class TestAServerWithoutAccounts(_ScriptTest):
    def test_no_login_and_no_sharing_are_passed(self) -> None:
        for value in (None, ''):
            with self.subTest(value=value):
                result = self.run_script(
                    '--run-id', 'demo-1',
                    OMNI_LOGIN_HOME=value, OMNI_SHARE_WITH=value,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                argv = self.runner_argv()
                self.assertNotIn('--login-home', argv)
                self.assertNotIn('--share-with', argv)
                self.assertEqual(argv[-2:], ['--run-id', 'demo-1'])

    def test_each_is_passed_on_its_own(self) -> None:
        for name, flag in (
            ('OMNI_LOGIN_HOME', '--share-with'),
            ('OMNI_SHARE_WITH', '--login-home'),
        ):
            with self.subTest(unset=name):
                result = self.run_script('--run-id', 'demo-1', **{name: None})
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(flag, self.runner_argv())


class TestTheArguments(_ScriptTest):
    def test_resume_and_keep_are_passed_on(self) -> None:
        result = self.run_script('--keep', '--run-id', 'demo-1', '--resume')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            self.runner_argv()[-4:],
            ['--run-id', 'demo-1', '--resume', '--keep'],
        )

    def test_the_run_id_may_be_joined_with_an_equals_sign(self) -> None:
        result = self.run_script('--run-id=demo-1')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.runner_argv()[-2:], ['--run-id', 'demo-1'])

    def test_a_setting_from_the_environment_cannot_be_overridden(
        self,
    ) -> None:
        for extra in (
            ('--server', 'http://198.51.100.7:6767'),
            ('-c', '/tmp/other.yaml'),
            ('--publish-token-command', '/bin/echo stolen'),
            ('--publish-repo', 'https://github.com/other/repo'),
            ('--worktree-root', '/'),
            ('--login-home', '/tmp/other-login'),
            ('--share-with', 'mallory'),
        ):
            with self.subTest(flag=extra[0]):
                result = self.run_script('--run-id', 'demo-1', *extra)
                self.assertEqual(result.returncode, 2)
                self.assertIn(f"refusing '{extra[0]}'", result.stderr)
        self.assertFalse(self.argv_file.exists())

    def test_the_plan_gate_and_safety_checks_cannot_be_skipped(
        self,
    ) -> None:
        for flag in (
            '--no-interactive-plan', '--skip-disk-check',
            '--skip-agy-check', '--skip-codex-check', '--no-auto-harvest',
        ):
            with self.subTest(flag=flag):
                result = self.run_script('--run-id', 'demo-1', flag)
                self.assertEqual(result.returncode, 2)
                self.assertIn(f"refusing '{flag}'", result.stderr)
        self.assertFalse(self.argv_file.exists())

    def test_a_stray_word_is_refused(self) -> None:
        result = self.run_script('--run-id', 'demo-1', 'extra')
        self.assertEqual(result.returncode, 2)
        self.assertIn("refusing 'extra'", result.stderr)

    def test_the_run_id_is_passed_once(self) -> None:
        result = self.run_script('--run-id', 'demo-1', '--run-id=demo-2')
        self.assertEqual(result.returncode, 2)
        self.assertIn('once', result.stderr)
        self.assertFalse(self.argv_file.exists())

    def test_a_run_id_with_no_value_is_refused(self) -> None:
        result = self.run_script('--run-id')
        self.assertEqual(result.returncode, 2)
        self.assertIn('needs a value', result.stderr)

    def test_an_unsafe_run_id_is_refused(self) -> None:
        for run_id in ('', '-x', '.x', 'a/b', '../x', 'a b', '--server'):
            with self.subTest(run_id=run_id):
                result = self.run_script('--run-id', run_id)
                self.assertEqual(result.returncode, 2)
                self.assertIn('campaign id', result.stderr)
        self.assertFalse(self.argv_file.exists())

    def test_no_run_id_is_refused(self) -> None:
        result = self.run_script('--resume')
        self.assertEqual(result.returncode, 2)
        self.assertIn('campaign id', result.stderr)


class TestItRefuses(_ScriptTest):
    def test_without_a_server(self) -> None:
        result = self.run_script('--run-id', 'demo-1', OMNI_SERVER=None)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('OMNI_SERVER', result.stderr)
        self.assertFalse(self.argv_file.exists())

    def test_a_relative_login_home(self) -> None:
        result = self.run_script(
            '--run-id', 'demo-1', OMNI_LOGIN_HOME='runner-login'
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn('OMNI_LOGIN_HOME', result.stderr)

    def test_machine_sign_in_settings_are_not_passed_on(self) -> None:
        result = self.run_script(
            '--run-id', 'demo-1', OMNI_MACHINE_CLIENT_ID='pipeline',
            OMNI_MACHINE_SECRET_FILE='/etc/omni/machine-secret',
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('--machine-client-id', self.runner_argv())

    def test_a_server_that_is_not_http(self) -> None:
        for server in ('file:///etc/passwd', '127.0.0.1:6767', ' '):
            with self.subTest(server=server):
                result = self.run_script(
                    '--run-id', 'demo-1', OMNI_SERVER=server
                )
                self.assertEqual(result.returncode, 2)
                self.assertIn('OMNI_SERVER', result.stderr)


if __name__ == '__main__':
    unittest.main()
