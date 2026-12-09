"""A runner asking the sbx service to make VMs for it."""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from unittest import mock

from sbx_omnigent import egress
from sbx_omnigent.image import ImageError
from sbx_omnigent.pipeline.image_spec import ImageSpec, tag_for
from sbx_omnigent.sbx_access import names
from sbx_omnigent.sbx_access.calls import Sbx
from sbx_omnigent.sbx_access.client import ServiceAccess, ServiceError
from sbx_omnigent.sbx_access.config import Caller
from sbx_omnigent.sbx_access.recipes import ImageStatus, build_budget_s
from sbx_omnigent.vm_budget.record import BudgetError
from tests.support.sbx_service import serve_in_thread
from tests.support.sbx_vms import FakeImages, FakeVms

#: This test process, as the runner the service answers.
_ME = Caller('run-test', os.geteuid(), 'alpha', '/srv/runs/alpha')


class _Served(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.mkdtemp(prefix='sbx-client-')
        self.addCleanup(shutil.rmtree, folder, True)
        self.path = os.path.join(folder, 'sbx.sock')
        self.vms = FakeVms()
        self.images = FakeImages(self.vms)
        self.said: list[str] = []

    def start(self, callers: dict[int, Caller] | None = None) -> None:
        serve_in_thread(
            self, self.path, {_ME.uid: _ME} if callers is None else callers,
            sbx=Sbx(vms=self.vms.vms(), images=self.images.images()),
            say=self.said.append,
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


_SPEC = ImageSpec(
    base='ghcr.io/example/host:v1', setup='make toolchain', memory='6g'
)


class TestAnImage(_Served):
    def build(self, access: ServiceAccess, spec: ImageSpec = _SPEC) -> str:
        return access.build_image(
            name=access.box_name('image-build', 'app'), pipeline='app',
            spec=spec,
        )

    def test_the_service_says_its_tag_and_whether_it_is_built(self) -> None:
        self.start()
        with mock.patch('click.echo'):
            status = ServiceAccess(self.path).image_status('app', _SPEC)
        self.assertEqual(status, ImageStatus(tag_for('app', _SPEC), False))

    def test_a_build_comes_back_with_the_services_tag(self) -> None:
        self.start()
        self.assertEqual(
            self.build(ServiceAccess(self.path)), tag_for('app', _SPEC)
        )

    def test_the_build_is_charged_to_this_runners_claim(self) -> None:
        self.start()
        access = ServiceAccess(self.path)
        self.build(access)
        ((uid, name, memory),) = self.vms.claimed
        self.assertEqual((uid, memory), (_ME.uid, '6g'))
        self.assertTrue(names.is_callers(name, 'image-build', 'alpha'))

    def test_the_service_refusing_is_an_image_error(self) -> None:
        self.vms.budget_error = BudgetError('no room was set aside')
        self.start()
        with self.assertRaisesRegex(ImageError, 'no room'):
            self.build(ServiceAccess(self.path))

    def test_no_service_is_an_image_error(self) -> None:
        access = ServiceAccess(self.path)
        with self.assertRaisesRegex(ImageError, self.path), \
                mock.patch('click.echo'):
            access.image_status('app', _SPEC)

    def test_what_the_service_would_refuse_is_never_sent(self) -> None:
        self.start()
        access = ServiceAccess(self.path)
        long_setup = _SPEC.model_copy(update={'setup': 'x' * 49_153})
        with self.assertRaisesRegex(ImageError, 'at most 48 KiB'):
            access.build_image(
                name='image-build-alpha-app-3fa2c1', pipeline='app',
                spec=long_setup,
            )
        self.assertEqual((self.images.builds, self.said), ([], []))


class TestTheBuildsBudget(unittest.TestCase):
    def test_it_covers_the_setups_own_timeout(self) -> None:
        longer = _SPEC.model_copy(update={'timeout_s': 7200.0})
        self.assertEqual(
            build_budget_s(longer) - build_budget_s(_SPEC),
            7200.0 - _SPEC.timeout_s,
        )

    def test_it_grows_with_each_plugin(self) -> None:
        one = _SPEC.model_copy(update={'claude_plugins': ('a@m',)})
        two = _SPEC.model_copy(update={'claude_plugins': ('a@m', 'b@m')})
        self.assertGreater(build_budget_s(two), build_budget_s(one))
        self.assertGreater(build_budget_s(one), build_budget_s(_SPEC))


if __name__ == '__main__':
    unittest.main()
