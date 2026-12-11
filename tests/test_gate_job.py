"""A gate run by the runner itself, with the branch mounted."""

from __future__ import annotations

import tempfile
import unittest
from unittest import mock

from sbx_omnigent import verify
from sbx_omnigent.gate_job import GateJob, run_here
from sbx_omnigent.sbx_access.access import DirectAccess

_JOB = GateJob(
    script='make test', demo_script='./demo', image='img:1',
    egress=('pypi.org',), cpus=4, memory='8g', user='gate',
    timeout_s=900.0,
)
_OK = verify.VerifyOutcome(ok=True, exit_code=0, output='ok')


class TestRunningHere(unittest.TestCase):
    def test_the_branch_is_mounted_and_the_job_passed_on(self) -> None:
        with mock.patch.object(
            verify, 'run_verification', return_value=_OK
        ) as ran:
            self.assertIs(run_here('verify-x-1a2b3c', '/w/b', _JOB), _OK)
        self.assertEqual(ran.call_args.kwargs, {
            'name': 'verify-x-1a2b3c', 'workspace': '/w/b',
            'script': 'make test', 'demo_script': './demo',
            'image': 'img:1', 'egress': ('pypi.org',), 'cpus': 4,
            'memory': '8g', 'user': 'gate', 'timeout_s': 900.0,
        })

    def test_a_runner_of_the_servers_user_runs_it_here(self) -> None:
        with tempfile.TemporaryDirectory() as root, mock.patch.object(
            verify, 'run_verification', return_value=_OK
        ) as ran:
            outcome = DirectAccess(root).run_gate(
                name='verify-x-1a2b3c', workspace='/w/b', job=_JOB
            )
        self.assertIs(outcome, _OK)
        self.assertEqual(ran.call_args.kwargs['egress'], ('pypi.org',))


if __name__ == '__main__':
    unittest.main()
