"""Signing the runner in to a server with accounts, as a login.

Hermetic: Omnigent's token store is a fake, the API is a fake
transport, and the login home is a temporary directory, so no test
opens a socket or reads a real login.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
from collections.abc import Iterator
from pathlib import Path
from unittest import mock

from sbx_omnigent import server_auth
from sbx_omnigent.bearer_transport import BearerTransport, ServerRefusedToken
from sbx_omnigent.server_auth import (
    LoginFailed,
    LoginHome,
    LoginToken,
    OmnigentLoginStore,
    check_login_files,
    signed_in_account,
)
from sbx_omnigent.swarm_session import SwarmSessionError

_SERVER = 'http://127.0.0.1:6767'


class _Store:
    """Omnigent's login store, scripted read by read."""

    def __init__(
        self,
        loads: list[str | None],
        renewals: list[str | None] | None = None,
        status: str = 'ok',
    ) -> None:
        self.loads = loads
        self.renewals = renewals or []
        self.stored_status = status
        self.renewed = 0

    def load(self, server: str) -> str | None:
        return self.loads.pop(0) if self.loads else None

    def renew(self, server: str) -> str | None:
        self.renewed += 1
        return self.renewals.pop(0) if self.renewals else None

    def status(self, server: str) -> str:
        return self.stored_status


class _Transport:
    """Answers each request from a script of statuses and bodies."""

    def __init__(self, answers: list[tuple[int, bytes]]) -> None:
        self.answers = answers
        self.headers: list[dict[str, str]] = []
        self.urls: list[str] = []
        self.stream_headers: list[dict[str, str]] = []

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        body: bytes | None,
        timeout: float,
    ) -> tuple[int, bytes]:
        self.urls.append(url)
        self.headers.append(dict(headers))
        return self.answers.pop(0)

    def iter_lines(
        self, url: str, *, headers: dict[str, str], read_timeout: float
    ) -> Iterator[str]:
        self.stream_headers.append(dict(headers))
        return iter([])


def _home() -> LoginHome:
    return LoginHome(Path('/srv/runner-login'))


class TestLoginHome(unittest.TestCase):
    def test_a_relative_one_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            LoginHome(Path('runner-login'))

    def test_the_store_is_omnigents_folder_inside_it(self) -> None:
        self.assertEqual(
            _home().data_dir, Path('/srv/runner-login/.omnigent')
        )

    def test_the_login_command_names_the_home_and_the_server(self) -> None:
        self.assertEqual(
            _home().login_command(_SERVER),
            'env HOME=/srv/runner-login omnigent login '
            'http://127.0.0.1:6767',
        )


class TestLoginToken(unittest.TestCase):
    def test_a_stored_token_is_used(self) -> None:
        token = LoginToken(_SERVER, _home(), _Store(['jwt-1']))
        self.assertEqual(token.current(), 'jwt-1')

    def test_one_near_expiry_is_renewed(self) -> None:
        store = _Store([None], renewals=['jwt-2'])
        self.assertEqual(
            LoginToken(_SERVER, _home(), store).current(), 'jwt-2'
        )

    def test_a_login_that_cannot_be_renewed_names_the_fix(self) -> None:
        token = LoginToken(_SERVER, _home(), _Store([None]))
        with self.assertRaises(LoginFailed) as caught:
            token.current()
        self.assertIn(
            'env HOME=/srv/runner-login omnigent login', str(caught.exception)
        )

    def test_a_refused_token_is_renewed(self) -> None:
        store = _Store(['jwt-1'], renewals=['jwt-2'])
        token = LoginToken(_SERVER, _home(), store)
        self.assertEqual(token.refresh(token.current()), 'jwt-2')

    def test_a_refused_token_renewal_cannot_replace_stops(self) -> None:
        # The store hands back the same token while it is not near
        # expiry, so the refused login itself is dead.
        store = _Store(['jwt-1'], renewals=['jwt-1'])
        token = LoginToken(_SERVER, _home(), store)
        with self.assertRaises(LoginFailed):
            token.refresh(token.current())

    def test_a_refused_token_with_no_renewal_stops(self) -> None:
        token = LoginToken(_SERVER, _home(), _Store(['jwt-1']))
        with self.assertRaises(LoginFailed):
            token.refresh(token.current())

    def test_workers_asking_at_once_read_the_store_one_at_a_time(
        self,
    ) -> None:
        inside = threading.Event()
        overlapped: list[bool] = []

        class _SlowStore(_Store):
            def load(self, server: str) -> str | None:
                overlapped.append(inside.is_set())
                inside.set()
                threading.Event().wait(0.01)
                inside.clear()
                return 'jwt-1'

        token = LoginToken(_SERVER, _home(), _SlowStore([]))
        workers = [
            threading.Thread(target=token.current) for _ in range(4)
        ]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join()
        self.assertEqual(overlapped, [False] * 4)

    def test_a_login_failure_is_a_session_error(self) -> None:
        self.assertTrue(issubclass(LoginFailed, SwarmSessionError))


class TestOmnigentLoginStore(unittest.TestCase):
    def test_each_call_reads_the_login_homes_store(self) -> None:
        seen: list[str | None] = []

        def load_token(
            server: str, *, min_remaining_seconds: float = 0.0
        ) -> str:
            seen.append(os.environ.get('OMNIGENT_DATA_DIR'))
            return 'jwt-1'

        with mock.patch.object(server_auth, 'load_token', load_token):
            OmnigentLoginStore(_home()).load(_SERVER)
        self.assertEqual(seen, ['/srv/runner-login/.omnigent'])

    def test_the_environment_is_put_back_afterwards(self) -> None:
        with (
            mock.patch.dict(os.environ, {'OMNIGENT_DATA_DIR': '/other'}),
            mock.patch.object(
                server_auth, 'refresh_stored_token', lambda server: 'jwt-2'
            ),
        ):
            OmnigentLoginStore(_home()).renew(_SERVER)
            self.assertEqual(os.environ['OMNIGENT_DATA_DIR'], '/other')

    def test_an_unset_environment_stays_unset(self) -> None:
        env = {k: v for k, v in os.environ.items()
               if k != 'OMNIGENT_DATA_DIR'}
        with (
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch.object(
                server_auth, 'stored_token_status', lambda server: 'ok'
            ),
        ):
            OmnigentLoginStore(_home()).status(_SERVER)
            self.assertNotIn('OMNIGENT_DATA_DIR', os.environ)

    def test_a_token_near_expiry_is_not_used(self) -> None:
        load_token = mock.Mock(return_value='jwt-1')
        with mock.patch.object(server_auth, 'load_token', load_token):
            OmnigentLoginStore(_home()).load(_SERVER)
        self.assertGreater(
            load_token.call_args.kwargs['min_remaining_seconds'], 0
        )


class TestTheLoginFiles(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = LoginHome(Path(tmp.name).resolve())
        self.home.data_dir.mkdir(mode=0o700)
        self.tokens = self.home.data_dir / 'auth_tokens.json'
        self.tokens.write_text(json.dumps({_SERVER: {'token': 'x'}}))
        self.tokens.chmod(0o600)

    def check(self, status: str = 'ok') -> None:
        check_login_files(self.home, _Store([], status=status), _SERVER)

    def test_a_private_login_passes(self) -> None:
        self.check()

    def test_a_home_with_no_login_names_the_command(self) -> None:
        self.tokens.unlink()
        with self.assertRaises(LoginFailed) as caught:
            self.check()
        self.assertIn('omnigent login', str(caught.exception))

    def test_a_store_open_to_other_users_is_refused(self) -> None:
        self.home.data_dir.chmod(0o755)
        with self.assertRaises(LoginFailed) as caught:
            self.check()
        self.assertIn('other users', str(caught.exception))

    def test_a_token_file_open_to_other_users_is_refused(self) -> None:
        self.tokens.chmod(0o644)
        with self.assertRaises(LoginFailed) as caught:
            self.check()
        self.assertIn('other users', str(caught.exception))

    def test_a_login_to_another_server_url_is_refused(self) -> None:
        with self.assertRaises(LoginFailed) as caught:
            self.check(status='absent')
        self.assertIn('exactly', str(caught.exception))


def _me(user_id: object, is_admin: object = False) -> tuple[int, bytes]:
    return 200, json.dumps(
        {'user_id': user_id, 'is_admin': is_admin}
    ).encode()


class TestSignedInAccount(unittest.TestCase):
    def test_a_non_admin_account_is_named(self) -> None:
        transport = _Transport([_me('pipeline')])
        self.assertEqual(signed_in_account(transport, _SERVER), 'pipeline')
        self.assertEqual(transport.urls, [f'{_SERVER}/v1/me'])

    def test_an_admin_account_is_refused(self) -> None:
        with self.assertRaises(LoginFailed) as caught:
            signed_in_account(_Transport([_me('alice', True)]), _SERVER)
        self.assertIn('admin', str(caught.exception))

    def test_an_answer_with_no_account_is_refused(self) -> None:
        for answer in (_me(None), _me(''), (200, b'[]'), (200, b'nope')):
            with self.subTest(answer=answer):
                with self.assertRaises(LoginFailed):
                    signed_in_account(_Transport([answer]), _SERVER)

    def test_an_admin_flag_that_is_not_false_is_refused(self) -> None:
        with self.assertRaises(LoginFailed):
            signed_in_account(_Transport([_me('pipeline', 'no')]), _SERVER)

    def test_a_refusal_names_the_status(self) -> None:
        with self.assertRaises(LoginFailed) as caught:
            signed_in_account(_Transport([(503, b'{}')]), _SERVER)
        self.assertIn('503', str(caught.exception))


class TestBearerTransport(unittest.TestCase):
    def call(self, transport: BearerTransport) -> int:
        status, _body = transport.request(
            'GET', f'{_SERVER}/v1/agents', headers={'Accept': 'x'},
            body=None, timeout=5.0,
        )
        return status

    def bearer(
        self, transport: _Transport, store: _Store
    ) -> BearerTransport:
        return BearerTransport(
            transport, LoginToken(_SERVER, _home(), store)
        )

    def test_the_token_rides_every_request(self) -> None:
        t = _Transport([(200, b'{}')])
        self.call(self.bearer(t, _Store(['jwt-1'])))
        self.assertEqual(t.headers[0]['Authorization'], 'Bearer jwt-1')
        self.assertEqual(t.headers[0]['Accept'], 'x')

    def test_the_callers_headers_are_not_changed(self) -> None:
        headers = {'Accept': 'x'}
        self.bearer(_Transport([(200, b'{}')]), _Store(['jwt-1'])).request(
            'GET', f'{_SERVER}/v1/agents', headers=headers, body=None,
            timeout=5.0,
        )
        self.assertEqual(headers, {'Accept': 'x'})

    def test_a_refused_token_is_renewed_and_retried_once(self) -> None:
        t = _Transport([(401, b'{}'), (200, b'{}')])
        store = _Store(['jwt-1'], renewals=['jwt-2'])
        self.assertEqual(self.call(self.bearer(t, store)), 200)
        self.assertEqual(t.headers[1]['Authorization'], 'Bearer jwt-2')

    def test_a_renewed_token_also_refused_stops(self) -> None:
        t = _Transport([(401, b'{}'), (401, b'{}')])
        store = _Store(['jwt-1'], renewals=['jwt-2'])
        with self.assertRaises(ServerRefusedToken):
            self.call(self.bearer(t, store))
        self.assertEqual(len(t.headers), 2)

    def test_other_statuses_pass_through_unretried(self) -> None:
        t = _Transport([(500, b'{}')])
        store = _Store(['jwt-1'])
        self.assertEqual(self.call(self.bearer(t, store)), 500)
        self.assertEqual(store.renewed, 0)

    def test_the_stream_carries_the_token(self) -> None:
        t = _Transport([])
        list(self.bearer(t, _Store(['jwt-1'])).iter_lines(
            f'{_SERVER}/v1/sessions/s/stream', headers={},
            read_timeout=5.0,
        ))
        self.assertEqual(
            t.stream_headers[0]['Authorization'], 'Bearer jwt-1'
        )


if __name__ == '__main__':
    unittest.main()
