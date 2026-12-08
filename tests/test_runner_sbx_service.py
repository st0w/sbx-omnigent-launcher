"""The runner reaches sbx through the sbx service when told to."""

from __future__ import annotations

import contextlib
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from click.testing import CliRunner, Result

from sbx_omnigent.runner import cli
from sbx_omnigent.sbx_access.access import DirectAccess
from sbx_omnigent.sbx_access.client import ServiceAccess


class TestTheRunnersSbx(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.config = self.tmp / 'pipeline.yaml'
        self.config.write_text('name: app\n')

    def start(self, *args: str, env: dict[str, str] | None = None) -> Result:
        loaded = mock.Mock(name='config')
        loaded.name = 'app'
        replaced: dict[str, mock.Mock] = {
            'load_pipeline': mock.Mock(return_value=loaded),
            'Ledger': mock.Mock(),
            'preflight_sbx': mock.Mock(),
            'resolve_publish_token': mock.Mock(),
            'read_operator_egress': mock.Mock(return_value=None),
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
                '-c', str(self.config),
                '--canonical-root', str(self.tmp),
                '--worktree-root', str(self.tmp),
                '--skip-disk-check', '--skip-agy-check', *args,
            ], env=env)

    def access(self) -> object:
        return self.patched['preflight_sbx'].call_args.args[1]

    def test_without_a_service_it_runs_sbx_itself(self) -> None:
        result = self.start(env={'OMNI_SBX_SERVICE': ''})
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIsInstance(self.access(), DirectAccess)

    def test_the_flag_names_the_service(self) -> None:
        result = self.start('--sbx-service', '/run/sbx.sock')
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIsInstance(self.access(), ServiceAccess)

    def test_the_environment_names_the_service(self) -> None:
        result = self.start(env={'OMNI_SBX_SERVICE': '/run/sbx.sock'})
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIsInstance(self.access(), ServiceAccess)

    def test_the_budget_judges_leases_by_the_services_listing(self) -> None:
        self.start('--sbx-service', '/run/sbx.sock')
        listed = self.patched['Ledger'].call_args.kwargs['listed']
        self.assertIs(listed.__self__, self.access())


if __name__ == '__main__':
    unittest.main()
