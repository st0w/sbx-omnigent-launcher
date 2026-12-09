"""The runner signs in to a server with accounts, and shares sessions.

Hermetic: the HTTP transport is a fake, the login is a temporary token
file, and the command's preflights are stubbed, so nothing opens a
socket or touches sbx.
"""

from __future__ import annotations

import contextlib
import json
import tempfile
import time
import unittest
from collections.abc import Iterator
from pathlib import Path
from unittest import mock

import click
from click.testing import CliRunner, Result

from sbx_omnigent.bearer_transport import ServerNeedsLogin
from sbx_omnigent.runner import cli, server_client
from sbx_omnigent.server_auth import LoginFailed, LoginHome
from sbx_omnigent.swarm_session import READ_ACCESS, SwarmSessionClient

_SERVER = 'http://127.0.0.1:6767'


class _Transport:
    """Answers ``/v1/me`` as a non-admin account; the rest empty."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, str, dict[str, str], object]] = []
        self.refuse = False

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        body: bytes | None,
        timeout: float,
    ) -> tuple[int, bytes]:
        decoded = json.loads(body) if body is not None else None
        self.sent.append((method, url, dict(headers), decoded))
        if self.refuse:
            return 401, b'{"detail": "Not authenticated"}'
        if url.endswith('/v1/me'):
            return 200, b'{"user_id": "pipeline", "is_admin": false}'
        return 200, b'{"data": []}'

    def iter_lines(
        self, url: str, *, headers: dict[str, str], read_timeout: float
    ) -> Iterator[str]:
        return iter([])


class _WithLogin(unittest.TestCase):
    """A login home holding a private login for the test server."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.home = self.tmp / 'runner-login'
        store = self.home / '.omnigent'
        store.mkdir(parents=True, mode=0o700)
        tokens = store / 'auth_tokens.json'
        tokens.write_text(json.dumps({_SERVER: {
            'token': 'jwt-1', 'user_id': 'pipeline',
            'expires_at': time.time() + 3600,
        }}))
        tokens.chmod(0o600)
        self.config = self.tmp / 'pipeline.yaml'
        self.config.write_text('name: p\n')


class TestSessionClient(_WithLogin):
    def setUp(self) -> None:
        super().setUp()
        self.transport = _Transport()
        patcher = mock.patch.object(
            server_client, 'UrllibTransport', lambda: self.transport
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def client(
        self, login: LoginHome | None, share_with: str | None = None
    ) -> SwarmSessionClient:
        return server_client.session_client(
            _SERVER,
            transport=server_client.server_transport(_SERVER, login=login),
            share_with=share_with,
            auto_approve=True,
        )

    def test_it_checks_the_account_before_anything_else(self) -> None:
        self.client(LoginHome(self.home))
        self.assertEqual(len(self.transport.sent), 1)
        _method, url, headers, _body = self.transport.sent[0]
        self.assertEqual(url, f'{_SERVER}/v1/me')
        self.assertEqual(headers['Authorization'], 'Bearer jwt-1')

    def test_requests_carry_the_login_token(self) -> None:
        client = self.client(LoginHome(self.home))
        client.list_builtin_agents()
        _method, url, headers, _body = self.transport.sent[1]
        self.assertTrue(url.startswith(f'{_SERVER}/v1/agents'))
        self.assertEqual(headers['Authorization'], 'Bearer jwt-1')

    def test_a_home_with_no_login_stops_before_any_request(self) -> None:
        with self.assertRaises(LoginFailed):
            self.client(LoginHome(self.tmp))
        self.assertEqual(self.transport.sent, [])

    def test_without_a_login_nothing_is_signed_in(self) -> None:
        self.client(None).list_builtin_agents()
        self.assertEqual(len(self.transport.sent), 1)
        self.assertNotIn('Authorization', self.transport.sent[0][2])

    def test_without_a_login_a_server_with_accounts_names_the_fix(
        self,
    ) -> None:
        self.transport.refuse = True
        with self.assertRaises(ServerNeedsLogin) as caught:
            self.client(None).list_builtin_agents()
        self.assertIn('--login-home', str(caught.exception))

    def test_sessions_are_shared_with_the_named_person(self) -> None:
        self.client(None, share_with='alice').share(
            'conv_1', level=READ_ACCESS
        )
        self.assertEqual(
            self.transport.sent[0][3], {'user_id': 'alice', 'level': 1}
        )


def _option(name: str) -> click.Option:
    flags = [
        p for p in cli.main.params
        if isinstance(p, click.Option) and name in p.opts
    ]
    if len(flags) != 1:
        raise AssertionError(f'{name} is not offered')
    return flags[0]


class TestCommand(_WithLogin):
    def invoke(self, *args: str, **stubs: mock.Mock) -> Result:
        replaced: dict[str, mock.Mock] = {
            'load_pipeline': mock.DEFAULT,
            'preflight_sbx': mock.DEFAULT,
            'resolve_publish_token': mock.DEFAULT,
            **stubs,
        }
        with contextlib.ExitStack() as stack:
            self.patched = {
                name: stack.enter_context(mock.patch.object(cli, name, new))
                for name, new in replaced.items()
            }
            return CliRunner().invoke(cli.main, [
                '-c', str(self.config), '--server', _SERVER,
                '--canonical-root', str(self.tmp),
                '--worktree-root', str(self.tmp), *args,
            ])

    def test_each_option_reads_its_environment_variable(self) -> None:
        for name, envvar in (
            ('--share-with', 'OMNI_SHARE_WITH'),
            ('--login-home', 'OMNI_LOGIN_HOME'),
        ):
            with self.subTest(name=name):
                option = _option(name)
                self.assertEqual(option.envvar, envvar)
                self.assertIsNone(
                    option.get_default(click.Context(cli.main))
                )

    def test_machine_sign_in_is_no_longer_offered(self) -> None:
        offered = {
            opt for p in cli.main.params if isinstance(p, click.Option)
            for opt in p.opts
        }
        self.assertFalse(
            offered & {'--machine-client-id', '--machine-secret-file'}
        )

    def test_a_bad_share_name_stops_before_any_preflight(self) -> None:
        result = self.invoke('--share-with', 'Alice')
        self.assertEqual(result.exit_code, 2, result.output)
        self.assertIn('--share-with', result.output)
        self.patched['preflight_sbx'].assert_not_called()

    def test_a_missing_login_home_stops_before_any_preflight(
        self,
    ) -> None:
        result = self.invoke('--login-home', str(self.tmp / 'missing'))
        self.assertEqual(result.exit_code, 2, result.output)
        self.assertIn('--login-home', result.output)
        self.patched['preflight_sbx'].assert_not_called()

    def test_sharing_without_a_login_stops_before_any_preflight(
        self,
    ) -> None:
        result = self.invoke('--share-with', 'alice')
        self.assertEqual(result.exit_code, 2, result.output)
        self.assertIn('--login-home', result.output)
        self.patched['preflight_sbx'].assert_not_called()

    def test_the_login_home_reaches_the_sign_in(self) -> None:
        sign_in = mock.Mock(side_effect=click.Abort)
        self.invoke(
            '--login-home', str(self.home), server_transport=sign_in,
        )
        login = sign_in.call_args.kwargs['login']
        self.assertEqual(login, LoginHome(self.home))

    def test_resume_the_run_and_the_install_use_one_connection(
        self,
    ) -> None:
        client = mock.Mock(name='client')
        make_client = mock.Mock(return_value=client)
        transport = mock.Mock(name='transport')
        result = self.invoke(
            '--login-home', str(self.home), '--share-with', 'alice',
            '--resume',
            '--skip-disk-check', '--skip-agy-check',
            server_transport=mock.Mock(return_value=transport),
            session_client=make_client,
            load_pipeline=mock.Mock(
                **{'return_value.name': 'p'}
            ),
            read_operator_egress=mock.Mock(return_value=None),
            preflight_egress=mock.Mock(),
            WorktreeManager=mock.Mock(
                **{'return_value.read_run_state.return_value': None}
            ),
            reclaim_for_resume=mock.DEFAULT,
            _resume_worktree_count=mock.Mock(return_value=0),
            preflight_disk=mock.DEFAULT,
            preflight_codex_auth=mock.DEFAULT,
            preflight_codex_login=mock.DEFAULT,
            ensure_pipeline_image=mock.DEFAULT,
            AgentInstaller=mock.DEFAULT,
            install_agents=mock.Mock(return_value={'build': 'ag_b'}),
            _drive=mock.DEFAULT,
            agy=mock.DEFAULT,
        )
        self.assertEqual(result.exit_code, 0, result.output)
        make_client.assert_called_once_with(
            _SERVER, transport=transport, share_with='alice',
            auto_approve=True,
        )
        drive = self.patched['_drive'].call_args.kwargs
        reclaim = self.patched['reclaim_for_resume'].call_args.kwargs
        self.assertIs(reclaim['client'], client)
        self.assertIs(drive['client'], client)
        self.patched['AgentInstaller'].assert_called_once_with(
            _SERVER, transport
        )
        self.assertEqual(drive['agent_ids'], {'build': 'ag_b'})


if __name__ == '__main__':
    unittest.main()
