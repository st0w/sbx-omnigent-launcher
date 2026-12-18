"""A read-only GitHub token, read from a token socket for git and gh.

Run: python -m unittest tests.test_github_token_socket
"""

from __future__ import annotations

import socket
import tempfile
import threading
import unittest
from pathlib import Path

import click
from click.testing import CliRunner, Result

from sbx_omnigent import github_token_socket
from sbx_omnigent.github_token_socket import (
    credential_request,
    read_token,
    wants_github,
)

_TOKEN = 'ghs_example'


class _SocketCase(unittest.TestCase):
    """A listening socket that answers one connection, when asked to."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'token.sock'
        self.listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.addCleanup(self.listener.close)
        self.listener.bind(str(self.path))
        self.listener.listen(1)
        self.release = threading.Event()

    def answer(self, data: bytes, *, hold: bool = False) -> None:
        """Answer the next connection with *data*, then close it."""
        def serve() -> None:
            conn, _ = self.listener.accept()
            with conn:
                conn.sendall(data)
                if hold:
                    self.release.wait(5)
        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(self.release.set)  # runs first: cleanups unwind

    def connected(self) -> bool:
        """:returns: Whether anything connected without an answer."""
        self.listener.setblocking(False)
        try:
            conn, _ = self.listener.accept()
        except BlockingIOError:
            return False
        conn.close()
        return True


class TestReadToken(_SocketCase):
    def test_it_returns_the_token_sent(self) -> None:
        self.answer(f'{_TOKEN}\n'.encode())
        self.assertEqual(read_token(self.path), _TOKEN)

    def test_a_token_without_a_newline_is_taken(self) -> None:
        self.answer(_TOKEN.encode())
        self.assertEqual(read_token(self.path), _TOKEN)

    def test_nothing_sent_means_the_mint_failed(self) -> None:
        self.answer(b'')
        with self.assertRaisesRegex(click.ClickException, 'journal'):
            read_token(self.path)

    def test_an_answer_that_is_not_one_token_is_refused(self) -> None:
        for data in (
            b'ghs_a ghs_b\n', b'ghs_a\nghs_b\n', b'ghs_a\r\n', b'\n',
            'ghs_é'.encode(), b'ghs_\x00',
        ):
            with self.subTest(data=data):
                self.answer(data)
                with self.assertRaises(click.ClickException) as caught:
                    read_token(self.path)
                self.assertIn(
                    'not a token', caught.exception.format_message()
                )

    def test_a_refusal_never_repeats_the_answer(self) -> None:
        self.answer(b'ghs_secret extra\n')
        with self.assertRaises(click.ClickException) as caught:
            read_token(self.path)
        self.assertNotIn('ghs_secret', caught.exception.format_message())

    def test_an_answer_too_long_for_a_token_is_refused(self) -> None:
        self.answer(b'a' * 70_000)
        with self.assertRaisesRegex(click.ClickException, 'longer than'):
            read_token(self.path)

    def test_a_missing_socket_is_refused(self) -> None:
        with self.assertRaisesRegex(click.ClickException, 'cannot read'):
            read_token(self.path.with_name('nowhere.sock'))

    def test_a_silent_socket_times_out(self) -> None:
        self.answer(b'', hold=True)
        with self.assertRaisesRegex(click.ClickException, 'within'):
            read_token(self.path, timeout=0.2)


class TestCredentialRequest(unittest.TestCase):
    def test_it_reads_the_keys_git_sends(self) -> None:
        request = credential_request(
            'protocol=https\nhost=github.com\npath=o/r.git\n'
        )
        self.assertEqual(
            (request.protocol, request.host), ('https', 'github.com')
        )

    def test_it_stops_at_a_blank_line(self) -> None:
        request = credential_request('protocol=https\n\nhost=github.com\n')
        self.assertIsNone(request.host)

    def test_a_line_without_a_value_is_ignored(self) -> None:
        request = credential_request('junk\nhost=github.com\n')
        self.assertEqual(request.host, 'github.com')

    def test_only_https_to_github_wants_a_token(self) -> None:
        for text, wanted in (
            ('protocol=https\nhost=github.com\n', True),
            ('protocol=http\nhost=github.com\n', False),
            ('protocol=https\nhost=example.com\n', False),
            ('protocol=https\nhost=github.com.example.com\n', False),
            ('protocol=https\n', False),
            ('', False),
        ):
            with self.subTest(text=text):
                self.assertEqual(
                    wants_github(credential_request(text)), wanted
                )


class TestTheCommand(_SocketCase):
    def invoke(self, *args: str, stdin: str = '') -> Result:
        return CliRunner().invoke(
            github_token_socket.main,
            ['--socket', str(self.path), *args],
            input=stdin,
        )

    def test_token_prints_only_the_token(self) -> None:
        self.answer(f'{_TOKEN}\n'.encode())
        result = self.invoke('token')
        self.assertEqual(
            (result.exit_code, result.stdout), (0, f'{_TOKEN}\n')
        )

    def test_a_failed_mint_prints_nothing_on_stdout(self) -> None:
        self.answer(b'')
        result = self.invoke('token')
        self.assertEqual((result.exit_code, result.stdout), (1, ''))

    def test_a_relative_socket_is_refused(self) -> None:
        result = CliRunner().invoke(
            github_token_socket.main, ['--socket', 'token.sock', 'token']
        )
        self.assertEqual(result.exit_code, 2, result.output)

    def test_git_gets_the_token_for_github(self) -> None:
        self.answer(f'{_TOKEN}\n'.encode())
        result = self.invoke(
            'git-credential', 'get',
            stdin='protocol=https\nhost=github.com\n\n',
        )
        self.assertEqual(
            (result.exit_code, result.stdout),
            (0, f'username=x-access-token\npassword={_TOKEN}\n'),
        )

    def test_git_gets_nothing_for_another_host(self) -> None:
        result = self.invoke(
            'git-credential', 'get',
            stdin='protocol=https\nhost=example.com\n\n',
        )
        self.assertEqual(
            (result.exit_code, result.stdout, self.connected()),
            (0, '', False),
        )

    def test_store_and_erase_do_nothing(self) -> None:
        for operation in ('store', 'erase'):
            with self.subTest(operation=operation):
                result = self.invoke(
                    'git-credential', operation,
                    stdin=f'protocol=https\nhost=github.com\n'
                          f'password={_TOKEN}\n\n',
                )
                self.assertEqual(
                    (result.exit_code, result.stdout, self.connected()),
                    (0, '', False),
                )


if __name__ == '__main__':
    unittest.main()
