"""A runner packing its branch for the sbx service's gate."""

from __future__ import annotations

import os
import shutil
import stat
import tarfile
import tempfile
import unittest

from sbx_omnigent import sbx_cli, verify
from sbx_omnigent.gate_job import GateJob
from sbx_omnigent.sbx_access.branch import (
    gate_budget_s,
    gate_request,
    outcome_of,
    pack,
)
from sbx_omnigent.sbx_access.gate_protocol import (
    MAX_SCRIPT,
    GateResult,
    GateStep,
)

_JOB = GateJob(
    script='make test', demo_script='./demo', image='img:1',
    egress=('pypi.org',), cpus=4, memory='8g', user='gate',
    timeout_s=900,
)


class _Clone(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix='sbx-branch-')
        self.addCleanup(shutil.rmtree, self.root, True)
        self.clone = os.path.join(self.root, 'clone')
        os.makedirs(os.path.join(self.clone, 'src'))
        self.write('src/main.py', b'print(1)\n')
        self.out = tempfile.TemporaryFile()
        self.addCleanup(self.out.close)

    def write(self, rel: str, data: bytes) -> str:
        path = os.path.join(self.clone, rel)
        with open(path, 'wb') as handle:
            handle.write(data)
        return path

    def members(self) -> dict[str, tarfile.TarInfo]:
        self.out.seek(0)
        with tarfile.open(fileobj=self.out) as tar:
            return {m.name: m for m in tar.getmembers()}


class TestPacking(_Clone):
    def test_every_file_goes_in(self) -> None:
        pack(self.clone, self.out)
        self.assertIn('./src/main.py', self.members())

    def test_the_size_is_the_tars(self) -> None:
        size = pack(self.clone, self.out)
        self.assertEqual(size, self.out.tell())
        self.assertEqual(size % 512, 0)

    def test_an_executable_stays_executable(self) -> None:
        path = self.write('run.sh', b'#!/bin/sh\n')
        os.chmod(path, 0o755)
        pack(self.clone, self.out)
        self.assertEqual(self.members()['./run.sh'].mode & 0o777, 0o755)

    def test_a_link_is_kept_as_a_link_never_followed(self) -> None:
        secret = os.path.join(self.root, 'secret')
        with open(secret, 'wb') as handle:
            handle.write(b'not the branch')
        os.symlink(secret, os.path.join(self.clone, 'leak'))
        pack(self.clone, self.out)
        member = self.members()['./leak']
        self.assertTrue(member.issym())
        self.assertEqual(member.linkname, secret)
        self.out.seek(0)
        self.assertNotIn(b'not the branch', self.out.read())

    def test_a_linked_folder_is_not_walked(self) -> None:
        outside = os.path.join(self.root, 'outside')
        os.makedirs(outside)
        with open(os.path.join(outside, 'x'), 'wb') as handle:
            handle.write(b'x')
        os.symlink(outside, os.path.join(self.clone, 'dir-link'))
        pack(self.clone, self.out)
        self.assertNotIn('./dir-link/x', self.members())


class TestRefusing(_Clone):
    def test_files_past_the_limit_are_refused_before_packing(self) -> None:
        self.write('big', b'x' * 5000)
        with self.assertRaises(verify.VerifyError) as caught:
            pack(self.clone, self.out, limit=4096)
        self.assertIn('is larger than', str(caught.exception))
        self.assertEqual(self.out.tell(), 0)

    def test_a_tar_past_the_limit_is_refused(self) -> None:
        # The files fit; the tar's headers and padding do not.
        with self.assertRaises(verify.VerifyError):
            pack(self.clone, self.out, limit=100)

    def test_a_clone_that_cannot_be_read(self) -> None:
        with self.assertRaises(verify.VerifyError) as caught:
            pack(os.path.join(self.root, 'gone'), self.out)
        self.assertIn('could not pack the branch', str(caught.exception))

    def test_an_unreadable_file(self) -> None:
        if os.geteuid() == 0:
            self.skipTest('root reads every file')
        path = self.write('locked', b'x')
        os.chmod(path, 0)
        self.addCleanup(os.chmod, path, stat.S_IRUSR | stat.S_IWUSR)
        with self.assertRaises(verify.VerifyError):
            pack(self.clone, self.out)


class TestTheRequest(unittest.TestCase):
    def test_it_carries_the_job_and_the_size(self) -> None:
        request = gate_request('verify-alpha-x-1a2b3c', _JOB, 2048)
        self.assertEqual(
            (request.script, request.demo_script, request.user,
             request.timeout_s, request.size),
            ('make test', './demo', 'gate', 900.0, 2048),
        )

    def test_it_never_carries_the_runners_allowlist(self) -> None:
        dumped = gate_request('verify-alpha-x-1a2b3c', _JOB, 1).model_dump()
        self.assertNotIn('egress', dumped)

    def test_a_job_the_service_refuses_names_its_limits(self) -> None:
        job = GateJob(**{**_JOB.__dict__, 'script': 'x' * (MAX_SCRIPT + 1)})
        with self.assertRaises(verify.VerifyError) as caught:
            gate_request('verify-alpha-x-1a2b3c', job, 1)
        self.assertIn(f'{MAX_SCRIPT // 1024} KiB', str(caught.exception))

    def test_the_budget_covers_each_step(self) -> None:
        one = GateJob(**{**_JOB.__dict__, 'demo_script': None})
        self.assertEqual(
            gate_budget_s(_JOB) - gate_budget_s(one),
            900 + verify.EXEC_MARGIN_S,
        )
        self.assertGreater(gate_budget_s(one), sbx_cli.CREATE_TIMEOUT_S)


class TestTheOutcome(unittest.TestCase):
    def test_each_step_gets_the_program_it_ran(self) -> None:
        result = GateResult(
            ok=False, exit_code=3, output='red', timed_out=False, steps=(
                GateStep(label='tests', exit_code=0, output='ok',
                         full_output='ok', timed_out=False),
                GateStep(label='demo', exit_code=3, output='red',
                         full_output='red!', timed_out=False),
            ),
        )
        outcome = outcome_of(result, _JOB)
        self.assertEqual(
            [(s.label, s.command, s.full_output) for s in outcome.steps],
            [('tests', 'make test', 'ok'), ('demo', './demo', 'red!')],
        )
        self.assertEqual(
            (outcome.ok, outcome.exit_code, outcome.output), (False, 3, 'red')
        )


if __name__ == '__main__':
    unittest.main()
