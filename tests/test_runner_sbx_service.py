"""The runner reaches sbx through the sbx service when told to."""

from __future__ import annotations

import contextlib
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import click
from click.testing import CliRunner, Result

from sbx_omnigent.runner import cli
from sbx_omnigent.sbx_access.access import DirectAccess
from sbx_omnigent.sbx_access.client import ServiceAccess
from sbx_omnigent.sbx_access.host_facts import LocalHost

#: The tag the image's builder named it.
_TAG = 'localhost/omni-sbx-app:0123456789abcdef'


class _Starting(unittest.TestCase):
    """The command, with everything past choosing sbx faked."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.config = self.tmp / 'pipeline.yaml'
        self.config.write_text('name: app\n')
        self.image: object = None
        self.verify: object = None
        self.skip_agy = True
        #: Side effects for named fakes, by the name each replaces.
        self.effects: dict[str, mock.Mock] = {}

    def start(self, *args: str, env: dict[str, str] | None = None) -> Result:
        loaded = mock.Mock(name='config')
        loaded.name = 'app'
        loaded.image = self.image
        loaded.verify = self.verify
        replaced: dict[str, mock.Mock] = {
            'load_pipeline': mock.Mock(return_value=loaded),
            'Ledger': mock.Mock(),
            'preflight_sbx': mock.Mock(),
            'resolve_publish_token': mock.Mock(),
            'read_operator_egress': mock.Mock(return_value=None),
            'preflight_egress': mock.Mock(),
            'preflight_disk': mock.Mock(),
            'preflight_codex_auth': mock.Mock(),
            'preflight_codex_login': mock.Mock(),
            'ensure_pipeline_image': mock.Mock(return_value=_TAG),
            'install_agents': mock.Mock(return_value={}),
            '_drive': mock.Mock(),
            'agy': mock.Mock(),
            'ensure_agy_harvester': mock.Mock(return_value=None),
            'require_served_agy': mock.Mock(),
            'require_served_codex': mock.Mock(),
            'notify_ready': mock.Mock(return_value=False),
        }
        for name, effect in self.effects.items():
            replaced[name].side_effect = effect.side_effect
        with contextlib.ExitStack() as stack:
            self.patched = {
                name: stack.enter_context(mock.patch.object(cli, name, new))
                for name, new in replaced.items()
            }
            return CliRunner().invoke(cli.main, [
                '-c', str(self.config),
                '--canonical-root', str(self.tmp),
                '--worktree-root', str(self.tmp),
                '--skip-disk-check',
                *(['--skip-agy-check'] if self.skip_agy else []), *args,
            ], env=env)

    def access(self) -> object:
        return self.patched['preflight_sbx'].call_args.args[1]


class TestTheRunnersSbx(_Starting):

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

    def test_the_egress_check_goes_through_the_service(self) -> None:
        self.start('--sbx-service', '/run/sbx.sock')
        check = self.patched['preflight_egress'].call_args
        self.assertIs(check.args[1], self.access())

    def test_the_image_is_built_through_the_service(self) -> None:
        self.image = mock.Mock(name='image')
        result = self.start('--sbx-service', '/run/sbx.sock')
        self.assertEqual(result.exit_code, 0, result.output)
        build = self.patched['ensure_pipeline_image'].call_args
        self.assertIs(build.args[1], self.access())

    def test_the_run_boots_the_image_its_builder_named(self) -> None:
        self.start('--sbx-service', '/run/sbx.sock')
        drive = self.patched['_drive'].call_args
        self.assertEqual(drive.kwargs['pipeline_image'], _TAG)


class TestTheGate(_Starting):
    """The gate's VM is made where the runner reaches sbx."""

    def test_a_gated_pipeline_runs_through_the_service(self) -> None:
        self.verify = mock.Mock(name='verify')
        result = self.start('--sbx-service', '/run/sbx.sock')
        self.assertEqual(result.exit_code, 0, result.output)
        drive = self.patched['_drive'].call_args
        self.assertIs(drive.kwargs['access'], self.access())

    def test_the_runner_reads_no_allowlist_for_the_service(self) -> None:
        self.verify = mock.Mock(name='verify')
        self.start('--sbx-service', '/run/sbx.sock')
        self.patched['read_operator_egress'].assert_not_called()
        drive = self.patched['_drive'].call_args
        self.assertIsNone(drive.kwargs['gate_egress'])

    def test_without_the_service_a_gate_runs_as_before(self) -> None:
        self.image = mock.Mock(name='image')
        self.verify = mock.Mock(name='verify')
        result = self.start(env={'OMNI_SBX_SERVICE': ''})
        self.assertEqual(result.exit_code, 0, result.output)
        self.patched['read_operator_egress'].assert_called_once()
        drive = self.patched['_drive'].call_args
        self.assertIsInstance(drive.kwargs['access'], DirectAccess)



class TestTheHost(_Starting):
    def test_the_disk_is_measured_where_the_service_keeps_vms(self) -> None:
        result = self.start('--sbx-service', '/run/sbx.sock')
        self.assertEqual(result.exit_code, 0, result.output)
        host = self.patched['preflight_disk'].call_args.kwargs['host']
        self.assertIs(host, self.access().host())

    def test_without_the_service_this_user_measures(self) -> None:
        result = self.start(env={'OMNI_SBX_SERVICE': ''})
        self.assertEqual(result.exit_code, 0, result.output)
        host = self.patched['preflight_disk'].call_args.kwargs['host']
        self.assertIsInstance(host, LocalHost)

    def test_through_the_service_no_harvester_is_started(self) -> None:
        self.skip_agy = False
        result = self.start('--sbx-service', '/run/sbx.sock')
        self.assertEqual(result.exit_code, 0, result.output)
        self.patched['ensure_agy_harvester'].assert_not_called()
        served = self.patched['require_served_agy']
        self.assertIs(served.call_args.args[1], self.access().host())

    def test_without_the_service_it_starts_one_as_before(self) -> None:
        self.skip_agy = False
        result = self.start(env={'OMNI_SBX_SERVICE': ''})
        self.assertEqual(result.exit_code, 0, result.output)
        self.patched['ensure_agy_harvester'].assert_called_once()
        self.patched['require_served_agy'].assert_not_called()


class TestCodex(_Starting):
    """The Codex credential agent VMs get is the server's user's."""

    def test_through_the_service_its_user_is_checked(self) -> None:
        result = self.start('--sbx-service', '/run/sbx.sock')
        self.assertEqual(result.exit_code, 0, result.output)
        served = self.patched['require_served_codex'].call_args
        self.assertIs(served.args[1], self.access().host())
        self.assertFalse(served.kwargs['skip_login'])

    def test_through_the_service_this_users_home_is_not_read(self) -> None:
        self.start('--sbx-service', '/run/sbx.sock')
        self.patched['preflight_codex_auth'].assert_not_called()
        self.patched['preflight_codex_login'].assert_not_called()

    def test_the_flag_skips_the_services_login_check(self) -> None:
        result = self.start(
            '--sbx-service', '/run/sbx.sock', '--skip-codex-check'
        )
        self.assertEqual(result.exit_code, 0, result.output)
        served = self.patched['require_served_codex'].call_args
        self.assertTrue(served.kwargs['skip_login'])

    def test_without_the_service_this_user_is_checked(self) -> None:
        result = self.start(env={'OMNI_SBX_SERVICE': ''})
        self.assertEqual(result.exit_code, 0, result.output)
        self.patched['preflight_codex_auth'].assert_called_once()
        self.patched['preflight_codex_login'].assert_called_once()
        self.patched['require_served_codex'].assert_not_called()


class TestTellingSystemd(_Starting):
    """
    systemd hears the run has started only after its credential checks,
    so an agent's ``systemctl start`` fails on a dead one; the egress
    check and the image build, which can take minutes, come after.
    """

    def setUp(self) -> None:
        super().setUp()
        self.skip_agy = False
        self.events: list[str] = []
        for name, step in (
            ('require_served_codex', 'codex'),
            ('require_served_agy', 'agy'),
            ('notify_ready', 'ready'),
            ('preflight_egress', 'egress'),
            ('ensure_pipeline_image', 'image'),
            ('ensure_agy_harvester', 'harvester'),
        ):
            self.effects[name] = self._step(step)

    def _step(self, step: str) -> mock.Mock:
        returns = {'image': _TAG, 'ready': False}.get(step)
        return mock.Mock(
            side_effect=lambda *a, **k: self.events.append(step) or returns
        )

    def test_after_the_credentials_before_the_slow_steps(self) -> None:
        result = self.start('--sbx-service', '/run/sbx.sock')
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(
            self.events, ['codex', 'agy', 'ready', 'egress', 'image']
        )

    def test_a_runner_with_its_own_sbx_tells_it_before_egress(self) -> None:
        result = self.start(env={'OMNI_SBX_SERVICE': ''})
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertLess(
            self.events.index('ready'), self.events.index('egress')
        )

    def test_a_refused_credential_tells_systemd_nothing(self) -> None:
        self.effects['require_served_codex'] = mock.Mock(
            side_effect=click.ClickException('expired')
        )
        result = self.start('--sbx-service', '/run/sbx.sock')
        self.assertEqual(result.exit_code, 1)
        self.assertNotIn('ready', self.events)


if __name__ == '__main__':
    unittest.main()
