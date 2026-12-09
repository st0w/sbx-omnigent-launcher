"""A runner asking the sbx service to make VMs for it."""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest

from sbx_omnigent import egress
from sbx_omnigent.sbx_access import names
from sbx_omnigent.sbx_access.calls import Sbx
from sbx_omnigent.sbx_access.client import ServiceAccess, ServiceError
from sbx_omnigent.sbx_access.config import Caller
from sbx_omnigent.vm_budget.record import BudgetError
from tests.support.sbx_service import serve_in_thread
from tests.support.sbx_vms import FakeVms

#: This test process, as the runner the service answers.
_ME = Caller('run-test', os.geteuid(), 'alpha', '/srv/runs/alpha')


class _Served(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.mkdtemp(prefix='sbx-client-')
        self.addCleanup(shutil.rmtree, folder, True)
        self.path = os.path.join(folder, 'sbx.sock')
        self.vms = FakeVms()
        self.said: list[str] = []

    def start(self, callers: dict[int, Caller] | None = None) -> None:
        serve_in_thread(
            self, self.path, {_ME.uid: _ME} if callers is None else callers,
            sbx=Sbx(vms=self.vms.vms()), say=self.said.append,
        )

    def check(self, access: ServiceAccess, hosts: tuple[str, ...] = (
        'a.example',
    )) -> tuple[egress.HostVerdict, ...]:
        name = access.box_name('egress-check', 'run-1')
        return access.check_egress(name=name, hosts=hosts, image='img:1')


class TestTheProject(_Served):
    def test_the_service_names_it(self) -> None:
        self.start()
        self.assertEqual(ServiceAccess(self.path).project(), 'alpha')

    def test_it_is_asked_once(self) -> None:
        self.start()
        access = ServiceAccess(self.path)
        access.project()
        access.project()
        self.assertEqual(len(self.said), 1)

    def test_vm_names_carry_it(self) -> None:
        self.start()
        name = ServiceAccess(self.path).box_name('egress-check', 'run-1')
        self.assertTrue(names.is_callers(name, 'egress-check', 'alpha'))

    def test_a_refused_user_has_none(self) -> None:
        self.start(callers={})
        with self.assertRaises(ServiceError):
            ServiceAccess(self.path).project()


class TestAnEgressCheck(_Served):
    def test_each_verdict_comes_back(self) -> None:
        self.vms.denied = frozenset({'b.example'})
        self.start()
        verdicts = self.check(
            ServiceAccess(self.path), ('a.example', 'b.example')
        )
        self.assertEqual(verdicts, (
            egress.HostVerdict('a.example', True, ''),
            egress.HostVerdict('b.example', False, 'denied'),
        ))

    def test_the_service_refusing_is_an_egress_check_error(self) -> None:
        self.vms.budget_error = BudgetError('no room was set aside')
        self.start()
        with self.assertRaisesRegex(egress.EgressCheckError, 'no room'):
            self.check(ServiceAccess(self.path))

    def test_no_service_is_an_egress_check_error(self) -> None:
        access = ServiceAccess(self.path)
        with self.assertRaisesRegex(egress.EgressCheckError, self.path):
            access.check_egress(
                name='egress-check-alpha-r-1', hosts=('a.example',),
                image='img:1',
            )

    def test_what_the_service_would_refuse_is_never_sent(self) -> None:
        self.start()
        access = ServiceAccess(self.path)
        for hosts, image in ((('a.example',), 'two words'),
                             (('*.example',), 'img:1')):
            with self.subTest(image=image), self.assertRaisesRegex(
                egress.EgressCheckError, 'plain host names'
            ):
                access.check_egress(
                    name='egress-check-alpha-r-1', hosts=hosts, image=image
                )
        self.assertEqual(self.vms.checked, [])


if __name__ == '__main__':
    unittest.main()
