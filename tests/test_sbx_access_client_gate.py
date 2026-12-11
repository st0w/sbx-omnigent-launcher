"""A runner having the sbx service run its verify gate."""

from __future__ import annotations

import io
import os
import shutil
import tarfile
import tempfile
import unittest

from sbx_omnigent import verify
from sbx_omnigent.gate_job import GateJob
from sbx_omnigent.sbx_access.calls import Sbx
from sbx_omnigent.sbx_access.client import ServiceAccess
from sbx_omnigent.sbx_access.config import Caller
from sbx_omnigent.sbx_access.protocol import MAX_REQUEST
from sbx_omnigent.vm_budget.record import BudgetError
from tests.support.sbx_service import serve_in_thread
from tests.support.sbx_vms import FakeVms

#: This test process, as the runner the service answers.
_ME = Caller('run-test', os.geteuid(), 'alpha', '/srv/runs/alpha')

_JOB = GateJob(
    script='make test', demo_script=None, image='img:1',
    egress=('runner.example',), cpus=None, memory='8g', user=None,
    timeout_s=60.0,
)


class _Served(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.mkdtemp(prefix='sbx-client-gate-')
        self.addCleanup(shutil.rmtree, folder, True)
        self.path = os.path.join(folder, 'sbx.sock')
        self.clone = os.path.join(folder, 'clone')
        os.makedirs(self.clone)
        self.write('Makefile', b'test:\n\ttrue\n')
        self.vms = FakeVms()
        self.said: list[str] = []
        scratch = os.path.join(folder, 'scratch')
        os.makedirs(scratch)
        serve_in_thread(
            self, self.path, {_ME.uid: _ME},
            sbx=Sbx(vms=self.vms.vms(scratch)), say=self.said.append,
        )
        self.access = ServiceAccess(self.path)

    def write(self, rel: str, data: bytes) -> None:
        with open(os.path.join(self.clone, rel), 'wb') as handle:
            handle.write(data)

    def gate(
        self, job: GateJob = _JOB, name: str = ''
    ) -> verify.VerifyOutcome:
        name = name or self.access.box_name('verify', 'app', 'r1', 'b')
        return self.access.run_gate(
            name=name, workspace=self.clone, job=job
        )

    def sent_names(self) -> list[str]:
        archive = self.vms.gates[0]['archive']
        assert isinstance(archive, bytes)
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            return sorted(tar.getnames())


class TestAGate(_Served):
    def test_the_service_gets_the_branch(self) -> None:
        self.gate()
        self.assertIn('./Makefile', self.sent_names())

    def test_the_tar_is_never_packed_into_itself(self) -> None:
        self.access.run_gate(
            name=self.access.box_name('verify', 'app', 'r1', 'b'),
            workspace=self.clone + '/', job=_JOB,
        )
        self.assertEqual(self.sent_names(), ['.', './Makefile'])

    def test_what_it_found_comes_back(self) -> None:
        outcome = self.gate()
        self.assertTrue(outcome.ok)
        self.assertEqual(
            [(s.label, s.command) for s in outcome.steps],
            [('tests', 'make test')],
        )

    def test_the_vm_gets_the_operators_list_not_the_runners(self) -> None:
        self.vms.allow = ('operator.example',)
        self.gate()
        self.assertEqual(self.vms.gates[0]['egress'], ('operator.example',))

    def test_the_log_names_the_gates_sandbox(self) -> None:
        self.gate()
        self.assertRegex(
            self.said[-1], r'run-test gate verify-alpha-app-r1-b-\w+: ok'
        )

    def test_a_failing_gate_is_an_outcome_not_an_error(self) -> None:
        self.vms.outcome = verify.VerifyOutcome(
            ok=False, exit_code=2, output='red', steps=(
                verify.StepOutcome('tests', 'x', 2, 'red', full_output='r'),
            ),
        )
        outcome = self.gate()
        self.assertEqual((outcome.ok, outcome.exit_code), (False, 2))


class TestRefusals(_Served):
    def test_a_gate_that_cannot_run(self) -> None:
        self.vms.gate_error = verify.VerifyError('prologue failed')
        with self.assertRaises(verify.VerifyError) as caught:
            self.gate()
        self.assertIn('prologue failed', str(caught.exception))

    def test_no_room_set_aside(self) -> None:
        self.vms.budget_error = BudgetError('no room was set aside')
        with self.assertRaises(verify.VerifyError) as caught:
            self.gate()
        self.assertIn('no room was set aside', str(caught.exception))

    def test_a_refusal_arrives_before_a_large_branch_is_read(self) -> None:
        # Larger than any socket buffer: the service hangs up mid-send.
        self.write('big', os.urandom(16 * 1024 * 1024))
        with self.assertRaises(verify.VerifyError) as caught:
            self.gate(name='verify-beta-app-r1-b-3fa2c1')
        self.assertIn('is not a name', str(caught.exception))
        self.assertEqual(self.vms.gates, [])

    def test_a_request_too_long_for_the_service(self) -> None:
        job = GateJob(**{**_JOB.__dict__, 'script': '"' * 32 * 1024,
                         'demo_script': '"' * 32 * 1024})
        with self.assertRaises(verify.VerifyError) as caught:
            self.gate(job)
        self.assertIn(f'at most {MAX_REQUEST:,}', str(caught.exception))

    def test_an_unreachable_service(self) -> None:
        access = ServiceAccess(self.path + '.gone')
        with self.assertRaises(verify.VerifyError):
            access.run_gate(
                name='verify-alpha-x-1a2b3c', workspace=self.clone, job=_JOB
            )


if __name__ == '__main__':
    unittest.main()
