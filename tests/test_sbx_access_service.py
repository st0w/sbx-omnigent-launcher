"""The sbx service answering runners over a real Unix socket."""

from __future__ import annotations

import os
import shutil
import socket
import tempfile
import threading
import unittest
from unittest import mock

import click

from sbx_omnigent.sbx_access import service
from sbx_omnigent.sbx_access.access import (
    DirectAccess,
    sbx_access,
)
from sbx_omnigent.sbx_access.calls import Sbx
from sbx_omnigent.sbx_access.client import ServiceAccess, ServiceError
from sbx_omnigent.sbx_access.config import Caller
from sbx_omnigent.sbx_access.peer import Peer, peer_of
from sbx_omnigent.vm_budget.listing import Listing
from sbx_omnigent.vm_budget.record import BudgetError
from tests.support.sbx_service import serve_in_thread
from tests.support.sbx_vms import FakeVms

#: This test process, as the runner the service answers.
_ME = Caller('run-test', os.geteuid(), 'test', '/srv/runs/test')


class _Fakesbx:
    """The sbx work, recorded and scripted."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.probe_error: click.ClickException | None = None
        self.list_error: BudgetError | None = None
        self.names = frozenset({'b', 'a'})

    def probe(self) -> None:
        self.calls.append('probe')
        if self.probe_error is not None:
            raise self.probe_error

    def listed(self) -> frozenset[str]:
        self.calls.append('list')
        if self.list_error is not None:
            raise self.list_error
        return self.names

    def sbx(self) -> Sbx:
        return Sbx(
            vms=FakeVms().vms(), probe=self.probe, listed=self.listed
        )


class TestOneConnection(unittest.TestCase):
    """:func:`service.handle`, over a socket pair."""

    def setUp(self) -> None:
        self.fake = _Fakesbx()
        self.said: list[str] = []

    def exchange(
        self, request: bytes, callers: dict[int, Caller] | None = None
    ) -> bytes:
        ours, theirs = socket.socketpair(socket.AF_UNIX)
        with ours:
            ours.sendall(request)
            service.handle(
                theirs,
                {_ME.uid: _ME} if callers is None else callers,
                sbx=self.fake.sbx(),
                say=self.said.append,
            )
            return ours.recv(65536)

    def test_a_probe_is_answered(self) -> None:
        reply = self.exchange(b'{"call":"probe"}\n')
        self.assertEqual(reply, b'{"ok":true}\n')

    def test_a_failed_probe_carries_sbxs_words(self) -> None:
        self.fake.probe_error = click.ClickException('daemon is stuck')
        reply = self.exchange(b'{"call":"probe"}\n')
        self.assertIn(b'"ok":false', reply)
        self.assertIn(b'daemon is stuck', reply)

    def test_a_listing_is_sorted(self) -> None:
        reply = self.exchange(b'{"call":"list"}\n')
        self.assertEqual(reply, b'{"ok":true,"sandboxes":["a","b"]}\n')

    def test_a_failed_listing_carries_the_reason(self) -> None:
        self.fake.list_error = BudgetError('cannot list sandboxes: x')
        self.assertIn(b'cannot list', self.exchange(b'{"call":"list"}\n'))

    def test_a_user_the_config_does_not_name_is_refused(self) -> None:
        reply = self.exchange(b'{"call":"list"}\n', callers={})
        self.assertIn(b'is not a user this service answers', reply)

    def test_another_users_entry_does_not_admit_this_one(self) -> None:
        other = Caller('run-other', _ME.uid + 1, 'other', '/srv/runs/other')
        reply = self.exchange(b'{"call":"list"}\n', callers={other.uid: other})
        self.assertIn(b'is not a user this service answers', reply)
        self.assertEqual(self.fake.calls, [])

    def test_a_refused_user_never_reaches_sbx(self) -> None:
        self.exchange(b'{"call":"list"}\n', callers={})
        self.assertEqual(self.fake.calls, [])

    def test_a_malformed_request_never_reaches_sbx(self) -> None:
        reply = self.exchange(b'{"call":"rm"}\n')
        self.assertIn(b"no call 'rm'", reply)
        self.assertEqual(self.fake.calls, [])

    def test_a_request_too_long_is_refused(self) -> None:
        reply = self.exchange(b'x' * (service.MAX_REQUEST + 2) + b'\n')
        self.assertIn(b'too long', reply)

    def test_a_request_without_its_newline_is_refused(self) -> None:
        ours, theirs = socket.socketpair(socket.AF_UNIX)
        with ours:
            ours.sendall(b'{"call":"probe"}')
            ours.shutdown(socket.SHUT_WR)
            service.handle(
                theirs, {_ME.uid: _ME}, sbx=self.fake.sbx(),
                say=self.said.append,
            )
            self.assertIn(b'ended before its newline', ours.recv(4096))

    def test_a_slow_request_is_refused(self) -> None:
        ours, theirs = socket.socketpair(socket.AF_UNIX)
        with ours, mock.patch.object(service, 'READ_TIMEOUT_S', 0.05):
            service.handle(
                theirs, {_ME.uid: _ME}, sbx=self.fake.sbx(),
                say=self.said.append,
            )
            self.assertIn(b'took too long', ours.recv(4096))

    def test_each_request_is_logged_with_its_user(self) -> None:
        self.exchange(b'{"call":"list"}\n')
        self.assertEqual(self.said, ['[sbx-service] run-test list: ok'])

    def test_each_refusal_is_logged(self) -> None:
        self.exchange(b'{"call":"list"}\n', callers={})
        self.assertIn('refused', self.said[0])

    def test_a_caller_at_its_cap_is_turned_away(self) -> None:
        full = service.PerCaller(1)
        full.take(_ME.uid)
        ours, theirs = socket.socketpair(socket.AF_UNIX)
        with ours:
            ours.sendall(b'{"call":"list"}\n')
            service.handle(
                theirs, {_ME.uid: _ME}, sbx=self.fake.sbx(),
                say=self.said.append, per_caller=full,
            )
            self.assertIn(b'requests open', ours.recv(4096))
        self.assertEqual(self.fake.calls, [])

    def test_a_vm_request_is_logged_with_its_sandbox(self) -> None:
        self.exchange(
            b'{"call":"check-egress","sandbox":"egress-check-test-r-1",'
            b'"image":"img","hosts":["a.example"]}\n'
        )
        self.assertEqual(self.said, [
            '[sbx-service] run-test check-egress egress-check-test-r-1: ok'
        ])


class TestPerCaller(unittest.TestCase):
    def test_each_caller_has_its_own_cap(self) -> None:
        caps = service.PerCaller(2)
        self.assertEqual(
            [caps.take(1), caps.take(1), caps.take(1), caps.take(2)],
            [True, True, False, True],
        )

    def test_a_closed_connection_frees_its_place(self) -> None:
        caps = service.PerCaller(1)
        caps.take(1)
        caps.give(1)
        self.assertTrue(caps.take(1))


class _Served(unittest.TestCase):
    """The service listening on a socket in a temporary folder."""

    def setUp(self) -> None:
        self.dir = tempfile.mkdtemp(prefix='sbx-svc-')
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.path = os.path.join(self.dir, 'sbx.sock')
        self.fake = _Fakesbx()
        self.said: list[str] = []

    def start(self, callers: dict[int, Caller] | None = None) -> None:
        serve_in_thread(
            self, self.path, {_ME.uid: _ME} if callers is None else callers,
            sbx=self.fake.sbx(), say=self.said.append,
        )


class TestTheClient(_Served):
    def test_a_probe_succeeds(self) -> None:
        self.start()
        ServiceAccess(self.path).probe()
        self.assertEqual(self.fake.calls, ['probe'])

    def test_a_failed_probe_is_refused_in_sbxs_words(self) -> None:
        self.fake.probe_error = click.ClickException('daemon is stuck')
        self.start()
        with self.assertRaises(ServiceError) as caught:
            ServiceAccess(self.path).probe()
        self.assertIn('daemon is stuck', caught.exception.format_message())

    def test_a_listing_names_the_user_who_answered(self) -> None:
        # The kernel's word for who answered, not the reply's.
        self.start()
        self.assertEqual(
            ServiceAccess(self.path).listing(),
            Listing(os.geteuid(), frozenset({'a', 'b'})),
        )

    def test_a_failed_listing_is_a_budget_error(self) -> None:
        self.fake.list_error = BudgetError('cannot list sandboxes: x')
        self.start()
        with self.assertRaises(BudgetError):
            ServiceAccess(self.path).listing()

    def test_a_refused_user_cannot_list(self) -> None:
        self.start(callers={})
        with self.assertRaises(BudgetError) as caught:
            ServiceAccess(self.path).listing()
        self.assertIn('not a user this service answers', str(caught.exception))

    def test_no_service_names_its_socket(self) -> None:
        with self.assertRaises(ServiceError) as caught:
            ServiceAccess(self.path).probe()
        self.assertIn(self.path, caught.exception.format_message())

    def test_no_service_cannot_list(self) -> None:
        with self.assertRaises(BudgetError):
            ServiceAccess(self.path).listing()

    def test_a_busy_service_turns_callers_away(self) -> None:
        with mock.patch.object(service, 'MAX_CONNECTIONS', 0):
            self.start()
            with self.assertRaises(ServiceError) as caught:
                ServiceAccess(self.path).probe()
        self.assertIn('busy', caught.exception.format_message())
        self.assertEqual(self.fake.calls, [])

    def test_many_callers_at_once_are_all_answered(self) -> None:
        self.start()
        results: list[Listing] = []
        threads = [
            threading.Thread(
                target=lambda: results.append(
                    ServiceAccess(self.path).listing()
                )
            )
            for _ in range(8)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(5)
        self.assertEqual(len(results), 8)


class TestAMalformedReply(unittest.TestCase):
    """A service that answers nonsense is refused, not trusted."""

    def test_it_is_refused(self) -> None:
        folder = tempfile.mkdtemp(prefix='sbx-svc-')
        self.addCleanup(shutil.rmtree, folder, True)
        path = os.path.join(folder, 'sbx.sock')
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
            listener.bind(path)
            listener.listen()

            def answer() -> None:
                conn, _ = listener.accept()
                with conn:
                    conn.recv(4096)
                    conn.sendall(b'{"ok": "maybe"}\n')

            thread = threading.Thread(target=answer, daemon=True)
            thread.start()
            with self.assertRaises(ServiceError) as caught:
                ServiceAccess(path).probe()
            thread.join(5)
        self.assertIn('malformed reply', caught.exception.format_message())


class TestThePeer(unittest.TestCase):
    def test_the_kernel_names_the_other_end(self) -> None:
        ours, theirs = socket.socketpair(socket.AF_UNIX)
        with ours, theirs:
            self.assertEqual(
                peer_of(theirs),
                Peer(pid=os.getpid(), uid=os.geteuid(), gid=os.getegid()),
            )

    def test_a_socket_without_a_peer_is_refused(self) -> None:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            with self.assertRaises(OSError):
                peer_of(sock)


class TestChoosingTheAccess(unittest.TestCase):
    def test_no_service_runs_sbx_here(self) -> None:
        self.assertIsInstance(sbx_access(None, '/srv/wt'), DirectAccess)

    def test_a_service_is_used_when_named(self) -> None:
        self.assertIsInstance(sbx_access('/run/sbx.sock', '/srv/wt'),
                              ServiceAccess)


if __name__ == '__main__':
    unittest.main()
