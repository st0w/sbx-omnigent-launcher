"""What a runner reads about sbx's host, itself or via the service."""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from unittest import mock

import click

from sbx_omnigent import agy, orphans
from sbx_omnigent.sbx_access.calls import Sbx, answer
from sbx_omnigent.sbx_access.client import ServiceAccess
from sbx_omnigent.sbx_access.config import Caller
from sbx_omnigent.sbx_access.host_client import (
    ASK_BUDGET_S,
    HostUnknown,
    ServiceHost,
)
from sbx_omnigent.sbx_access.host_facts import LocalHost
from sbx_omnigent.sbx_access.host_protocol import AgyState, AskHost, DiskState
from sbx_omnigent.sbx_access.protocol import (
    AnyRequest,
    ProtocolError,
    Reply,
    read_reply,
    read_request,
    write_reply,
)
from sbx_omnigent.vm_budget.listing import Listing
from sbx_omnigent.vm_budget.record import BudgetError
from tests.support.sbx_service import serve_in_thread
from tests.support.sbx_vms import FakeVms

_ALPHA = Caller('run-alpha', 1001, 'alpha', '/srv/runs/alpha')


class _Host:
    """The host as the service's user reads it, faked."""

    def __init__(self) -> None:
        self.free: int | OSError = 50_000_000_000
        self.layers = (3, 9_000_000_000)
        self.age: float | None = 60.0
        self.running = True

    def free_bytes(self) -> int:
        if isinstance(self.free, OSError):
            raise self.free
        return self.free

    def store_layers(self) -> tuple[int, int]:
        return self.layers

    def leaked(self) -> str | None:
        raise AssertionError('the service never words advice')

    def harvest_age_s(self) -> float | None:
        return self.age

    def harvester_running(self) -> bool:
        return self.running


class TestTheRequest(unittest.TestCase):
    def test_each_fact_it_names(self) -> None:
        for what in ('disk', 'agy'):
            with self.subTest(what=what):
                self.assertEqual(
                    read_request(
                        f'{{"call": "host", "what": "{what}"}}'.encode()
                    ),
                    AskHost(call='host', what=what),
                )

    def test_a_path_or_another_fact_is_refused(self) -> None:
        for line in (
            b'{"call": "host", "what": "token"}',
            b'{"call": "host", "what": "disk", "path": "/"}',
            b'{"call": "host"}',
        ):
            with self.subTest(line=line), self.assertRaises(ProtocolError):
                read_request(line)

    def test_the_facts_come_back_as_sent(self) -> None:
        for reply in (
            Reply(ok=True, disk=DiskState(free=1, layers=2, layer_bytes=3)),
            Reply(ok=True, agy=AgyState(age_s=12.5, running=True)),
            Reply(ok=True, agy=AgyState(age_s=None, running=False)),
        ):
            with self.subTest(reply=reply):
                self.assertEqual(read_reply(write_reply(reply)[:-1]), reply)

    def test_a_negative_size_is_refused(self) -> None:
        with self.assertRaises(ProtocolError):
            read_reply(
                b'{"ok": true, "disk": '
                b'{"free": -1, "layers": 0, "layer_bytes": 0}}'
            )


class TestTheServiceAnswers(unittest.TestCase):
    def setUp(self) -> None:
        self.host = _Host()
        self.sbx = Sbx(vms=FakeVms().vms(None), host=self.host)

    def ask(self, what: str) -> Reply:
        return answer(
            AskHost.model_validate({'call': 'host', 'what': what}),
            _ALPHA, self.sbx,
        )

    def test_its_disk(self) -> None:
        self.assertEqual(
            self.ask('disk').disk,
            DiskState(
                free=50_000_000_000, layers=3, layer_bytes=9_000_000_000
            ),
        )

    def test_a_disk_it_cannot_measure(self) -> None:
        self.host.free = OSError('no such device')
        reply = self.ask('disk')
        self.assertFalse(reply.ok)
        self.assertIn('cannot measure the disk sbx uses: no such device',
                      reply.error or '')

    def test_its_harvester(self) -> None:
        self.host.age, self.host.running = None, False
        self.assertEqual(
            self.ask('agy').agy, AgyState(age_s=None, running=False)
        )


class _Service:
    """Answers each request with the next reply, recording it."""

    def __init__(self, *replies: Reply | click.ClickException) -> None:
        self.replies = list(replies)
        self.asked: list[tuple[AnyRequest, float]] = []

    def __call__(
        self, request: AnyRequest, timeout_s: float
    ) -> tuple[Reply, int]:
        self.asked.append((request, timeout_s))
        reply = self.replies.pop(0)
        if isinstance(reply, click.ClickException):
            raise reply
        return reply, 0


_DISK = Reply(ok=True, disk=DiskState(free=7, layers=5, layer_bytes=11))
_AGY = Reply(ok=True, agy=AgyState(age_s=30.0, running=True))
_REFUSED = Reply(ok=False, error='uid 1001 is not a user this service answers')


class TestTheRunnersSide(unittest.TestCase):
    def host(
        self, *replies: Reply | click.ClickException, live: int = 2
    ) -> ServiceHost:
        self.service = _Service(*replies)
        self.listed = live
        return ServiceHost(self.service, self.listing)

    def listing(self) -> Listing:
        if self.listed < 0:
            raise BudgetError('cannot list sandboxes')
        return Listing(0, frozenset(f'vm-{i}' for i in range(self.listed)))

    def test_each_question_within_its_budget(self) -> None:
        self.host(_DISK).free_bytes()
        ((request, budget),) = self.service.asked
        self.assertEqual(request, AskHost(call='host', what='disk'))
        self.assertEqual(budget, ASK_BUDGET_S)

    def test_the_free_space_where_vms_live(self) -> None:
        self.assertEqual(self.host(_DISK).free_bytes(), 7)

    def test_free_space_it_cannot_learn_is_a_budget_error(self) -> None:
        for reply in (_REFUSED, Reply(ok=True),
                      click.ClickException('no socket')):
            with self.subTest(reply=reply), self.assertRaises(BudgetError):
                self.host(reply).free_bytes()

    def test_the_store(self) -> None:
        self.assertEqual(self.host(_DISK).store_layers(), (5, 11))
        self.assertEqual(self.host(_REFUSED).store_layers(), (0, 0))

    def test_leaked_images_beyond_the_live_vms(self) -> None:
        said = self.host(_DISK, live=2).leaked()
        self.assertIn('3 leaked guest disk image(s)', said or '')

    def test_no_leak_when_every_image_has_a_vm(self) -> None:
        self.assertIsNone(self.host(_DISK, live=5).leaked())

    def test_no_advice_when_it_cannot_tell(self) -> None:
        self.assertIsNone(self.host(_REFUSED).leaked())
        self.assertIsNone(self.host(_DISK, live=-1).leaked())

    def test_the_harvest(self) -> None:
        self.assertEqual(self.host(_AGY).harvest_age_s(), 30.0)
        self.assertTrue(self.host(_AGY).harvester_running())
        self.assertEqual(
            self.service.asked[0][0], AskHost(call='host', what='agy')
        )

    def test_a_harvest_it_cannot_learn_reads_as_stale(self) -> None:
        self.assertIsNone(self.host(_REFUSED).harvest_age_s())

    def test_whether_one_runs_is_never_guessed(self) -> None:
        with self.assertRaises(HostUnknown) as caught:
            self.host(_REFUSED).harvester_running()
        self.assertIn('the sbx service: uid 1001', caught.exception.message)


class TestTheLeakSentence(unittest.TestCase):
    def test_an_unknown_count_of_vms_is_never_zero(self) -> None:
        self.assertIsNone(orphans.leak_advice(4, 10, None))

    def test_only_an_excess_is_named(self) -> None:
        self.assertIsNone(orphans.leak_advice(2, 10, 2))
        self.assertIn('2 leaked', orphans.leak_advice(4, 10, 2) or '')


class TestLocalHost(unittest.TestCase):
    def test_each_fact_is_read_by_this_user(self) -> None:
        with mock.patch.object(
            orphans, 'layer_bytes', return_value=(1, 2)
        ), mock.patch.object(
            orphans, 'orphan_advice', return_value='leaked'
        ), mock.patch.object(
            agy, 'harvest_age_s', return_value=5.0
        ), mock.patch.object(agy, 'harvester_running', return_value=True):
            host = LocalHost()
            self.assertEqual(host.store_layers(), (1, 2))
            self.assertEqual(host.leaked(), 'leaked')
            self.assertEqual(host.harvest_age_s(), 5.0)
            self.assertTrue(host.harvester_running())

    def test_free_space_under_this_users_home(self) -> None:
        self.assertEqual(
            LocalHost().free_bytes(),
            shutil.disk_usage(os.path.expanduser('~')).free,
        )


#: This test process, as the runner the service answers.
_ME = Caller('run-test', os.geteuid(), 'alpha', '/srv/runs/alpha')


class TestThroughTheService(unittest.TestCase):
    def test_the_services_facts_reach_the_runner(self) -> None:
        folder = tempfile.mkdtemp(prefix='sbx-host-')
        self.addCleanup(shutil.rmtree, folder, True)
        path = os.path.join(folder, 'sbx.sock')
        serve_in_thread(
            self, path, {_ME.uid: _ME},
            sbx=Sbx(vms=FakeVms().vms(None), host=_Host()),
            say=lambda _line: None,
        )
        host = ServiceAccess(path).host()
        self.assertEqual(host.free_bytes(), 50_000_000_000)
        self.assertEqual(host.harvest_age_s(), 60.0)


if __name__ == '__main__':
    unittest.main()
