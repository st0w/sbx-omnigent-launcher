"""Who sent a reply, as the kernel says, under socket activation too."""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

from sbx_omnigent.sbx_access import client, peer
from sbx_omnigent.sbx_access.client import ServiceAccess, ServiceError
from sbx_omnigent.sbx_access.peer import (
    Peer,
    PeerError,
    hear_senders,
    peer_of,
    read_line,
)
from sbx_omnigent.vm_budget.listing import Listing

#: A service started on a listening socket it did not make, as systemd
#: starts one: it answers one connection on the inherited socket.
_ACTIVATED = '''
import socket, sys
listener = socket.socket(fileno=int(sys.argv[1]))
conn, _ = listener.accept()
conn.recv(4096)
conn.sendall(b'{"ok": true, "sandboxes": ["a"]}\\n')
conn.close()
'''

_ME = Peer(pid=os.getpid(), uid=os.geteuid(), gid=os.getegid())


def _pair(test: unittest.TestCase) -> tuple[socket.socket, socket.socket]:
    """A connected pair, closed when *test* ends."""
    ours, theirs = socket.socketpair(socket.AF_UNIX)
    test.addCleanup(ours.close)
    test.addCleanup(theirs.close)
    return ours, theirs


class TestReadingALine(unittest.TestCase):
    def test_it_comes_with_its_sender(self) -> None:
        ours, theirs = _pair(self)
        hear_senders(ours)
        theirs.sendall(b'hello\nrest')
        self.assertEqual(read_line(ours, 100), (b'hello', _ME))

    def test_one_sent_in_parts_is_joined(self) -> None:
        ours, theirs = _pair(self)
        hear_senders(ours)

        def send() -> None:
            theirs.sendall(b'hel')
            theirs.sendall(b'lo\n')

        sender = threading.Thread(target=send)
        sender.start()
        line, _sender = read_line(ours, 100)
        sender.join(5)
        self.assertEqual(line, b'hello')

    def test_one_without_credentials_is_refused(self) -> None:
        ours, theirs = _pair(self)  # the kernel was not asked for them
        theirs.sendall(b'hello\n')
        with self.assertRaises(PeerError):
            read_line(ours, 100)

    def test_one_from_two_users_is_refused(self) -> None:
        parts = iter([
            (b'hel', Peer(pid=10, uid=1000, gid=1000)),
            (b'lo\n', Peer(pid=11, uid=1001, gid=1001)),
        ])
        ours, _theirs = _pair(self)
        with mock.patch.object(peer, '_receive', lambda _s: next(parts)):
            with self.assertRaises(PeerError):
                read_line(ours, 100)

    def test_one_that_ends_early_is_refused(self) -> None:
        ours, theirs = _pair(self)
        hear_senders(ours)
        theirs.sendall(b'hel')
        theirs.close()
        with self.assertRaises(EOFError):
            read_line(ours, 100)

    def test_one_too_long_is_refused(self) -> None:
        ours, theirs = _pair(self)
        hear_senders(ours)
        theirs.sendall(b'helloworld')
        with self.assertRaises(ValueError):
            read_line(ours, 4)


class TestASocketSystemdMade(unittest.TestCase):
    """
    The process that answers is named, not the one that listened.

    Under socket activation systemd makes the listening socket and
    hands it to the service, so the socket's peer credentials name
    systemd. Here this process listens and a child answers.
    """

    def setUp(self) -> None:
        folder = tempfile.mkdtemp(prefix='sbx-peer-')
        self.addCleanup(shutil.rmtree, folder, True)
        self.path = os.path.join(folder, 'service.sock')
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.addCleanup(listener.close)
        listener.bind(self.path)
        listener.listen()
        self.service = subprocess.Popen(
            [sys.executable, '-I', '-c', _ACTIVATED, str(listener.fileno())],
            pass_fds=(listener.fileno(),),
        )
        self.addCleanup(self.service.wait, 5)

    def test_the_answering_process_is_named(self) -> None:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(5)
            hear_senders(sock)
            sock.connect(self.path)
            listened = peer_of(sock)
            sock.sendall(b'{}\n')
            _line, answered = read_line(sock, 100)
        self.assertEqual(listened.pid, os.getpid())
        self.assertEqual(answered.pid, self.service.pid)

    def test_a_listing_is_named_for_the_user_who_answered(self) -> None:
        self.assertEqual(
            ServiceAccess(self.path).listing(),
            Listing(os.geteuid(), frozenset({'a'})),
        )


class TestTheClient(unittest.TestCase):
    def test_a_listing_takes_the_replys_sender(self) -> None:
        sent = (b'{"ok": true, "sandboxes": []}', Peer(1, 4242, 4242))
        with (
            mock.patch.object(client, 'read_line', return_value=sent),
            mock.patch.object(socket.socket, 'connect'),
            mock.patch.object(socket.socket, 'sendall'),
        ):
            listing = ServiceAccess('/nowhere.sock').listing()
        self.assertEqual(listing, Listing(4242, frozenset()))

    def test_a_reply_without_its_sender_is_refused(self) -> None:
        with (
            mock.patch.object(
                client, 'read_line', side_effect=PeerError('no credentials')
            ),
            mock.patch.object(socket.socket, 'connect'),
            mock.patch.object(socket.socket, 'sendall'),
        ):
            with self.assertRaises(ServiceError) as caught:
                ServiceAccess('/nowhere.sock').probe()
        self.assertIn('no credentials', caught.exception.format_message())


if __name__ == '__main__':
    unittest.main()
