"""``omni-sbx-service``: started by systemd, refusing a bad start."""

from __future__ import annotations

import os
import socket
import tempfile
import unittest

import click
from click.testing import CliRunner

from sbx_omnigent.sbx_access import cli


class TestTheSystemdSocket(unittest.TestCase):
    def env(self, fds: str = '1') -> dict[str, str]:
        return {'LISTEN_PID': str(os.getpid()), 'LISTEN_FDS': fds}

    def test_the_passed_socket_is_used(self) -> None:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            listener = cli.systemd_listener(self.env(), os.dup(sock.fileno()))
            with listener:
                self.assertEqual(listener.family, socket.AF_UNIX)

    def test_without_systemd_it_refuses(self) -> None:
        with self.assertRaises(click.ClickException) as caught:
            cli.systemd_listener({})
        self.assertIn('systemd socket unit', caught.exception.message)

    def test_sockets_meant_for_another_process_are_refused(self) -> None:
        env = {'LISTEN_PID': str(os.getpid() + 1), 'LISTEN_FDS': '1'}
        with self.assertRaises(click.ClickException):
            cli.systemd_listener(env)

    def test_more_than_one_socket_is_refused(self) -> None:
        with self.assertRaises(click.ClickException):
            cli.systemd_listener(self.env('2'))

    def test_a_file_is_not_a_socket(self) -> None:
        with tempfile.TemporaryFile() as handle:
            with self.assertRaises(click.ClickException) as caught:
                cli.systemd_listener(self.env(), handle.fileno())
        self.assertIn('not a socket', caught.exception.message)

    def test_a_datagram_socket_is_refused(self) -> None:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            with self.assertRaises(click.ClickException) as caught:
                cli.systemd_listener(self.env(), os.dup(sock.fileno()))
        self.assertIn('Unix stream socket', caught.exception.message)

    def test_a_network_socket_is_refused(self) -> None:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            with self.assertRaises(click.ClickException):
                cli.systemd_listener(self.env(), os.dup(sock.fileno()))


class TestStarting(unittest.TestCase):
    def test_a_bad_config_stops_it_with_the_reason(self) -> None:
        res = CliRunner().invoke(
            cli.main, ['--config', '/nonexistent/sbx-service.yaml']
        )
        self.assertEqual(res.exit_code, 1)
        self.assertIn('/nonexistent', res.output)

    def test_the_config_is_required(self) -> None:
        self.assertNotEqual(CliRunner().invoke(cli.main, []).exit_code, 0)


if __name__ == '__main__':
    unittest.main()
