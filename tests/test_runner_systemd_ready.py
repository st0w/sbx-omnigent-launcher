"""A run started by systemd says when it has passed its checks.

Run: python -m unittest tests.test_runner_systemd_ready
"""

from __future__ import annotations

import os
import socket
import tempfile
import unittest

import click

from sbx_omnigent.runner.systemd_ready import NOTIFY_SOCKET, notify_ready


class _Listening(unittest.TestCase):
    """A datagram socket standing in for systemd's."""

    def listen(self, address: str) -> socket.socket:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.addCleanup(sock.close)
        sock.bind(address)
        sock.settimeout(5)
        return sock


class TestWithoutSystemd(unittest.TestCase):
    def test_nothing_is_sent(self) -> None:
        self.assertFalse(notify_ready({}))

    def test_an_empty_address_is_no_address(self) -> None:
        self.assertFalse(notify_ready({NOTIFY_SOCKET: ''}))


class TestAtAPath(_Listening):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = os.path.join(tmp.name, 'notify')
        self.sock = self.listen(self.path)
        self.environ = {NOTIFY_SOCKET: self.path, 'HOME': '/x'}

    def test_systemd_is_told_the_run_is_ready(self) -> None:
        notify_ready(self.environ)
        self.assertEqual(self.sock.recv(64), b'READY=1')

    def test_it_says_it_told_systemd(self) -> None:
        self.assertTrue(notify_ready(self.environ))

    def test_the_address_is_not_passed_on(self) -> None:
        notify_ready(self.environ)
        self.assertEqual(self.environ, {'HOME': '/x'})


class TestAnAbstractAddress(_Listening):
    def test_an_at_sign_names_the_abstract_namespace(self) -> None:
        name = f'omni-ready-test-{os.getpid()}'
        sock = self.listen(f'\0{name}')
        notify_ready({NOTIFY_SOCKET: f'@{name}'})
        self.assertEqual(sock.recv(64), b'READY=1')


class TestASendThatFails(unittest.TestCase):
    def test_the_run_ends_with_the_reason(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = os.path.join(tmp, 'gone')
            with self.assertRaisesRegex(
                click.ClickException, 'could not tell systemd'
            ):
                notify_ready({NOTIFY_SOCKET: missing})

    def test_a_relative_address_is_refused(self) -> None:
        with self.assertRaisesRegex(click.ClickException, 'absolute'):
            notify_ready({NOTIFY_SOCKET: 'notify'})


if __name__ == '__main__':
    unittest.main()
