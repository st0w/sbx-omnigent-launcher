"""The gate's steps run as the pipeline's gate user, when it names one.

Run: python -m unittest tests.test_verify_user
"""

from __future__ import annotations

import unittest

from sbx_omnigent.verify import VerifyError, run_verification
from tests.support.verify import FakeProc, FakeRunner


def _run(runner: FakeRunner, **kw: object) -> object:
    return run_verification(
        name='verify-r1-refactor', workspace='/wt/r1/nodes/refactor-verify',
        script='make test', image='img:tag', run=runner, **kw,
    )


def _execs(runner: FakeRunner) -> list[list[str]]:
    return [call for call in runner.calls if call[1] == 'exec']


class TestTheGateUser(unittest.TestCase):
    def test_the_tests_step_runs_as_the_user(self) -> None:
        runner = FakeRunner()
        _run(runner, user='gate')
        self.assertEqual(
            _execs(runner)[0][:5],
            ['sbx', 'exec', '-u', 'gate', 'verify-r1-refactor'],
        )

    def test_the_demo_step_runs_as_the_user(self) -> None:
        runner = FakeRunner()
        _run(runner, user='gate', demo_script='./demo.sh')
        self.assertEqual(
            [call[2:4] for call in _execs(runner)],
            [['-u', 'gate'], ['-u', 'gate']],
        )

    def test_no_user_keeps_the_image_default(self) -> None:
        runner = FakeRunner()
        _run(runner)
        self.assertEqual(
            _execs(runner)[0][:4],
            ['sbx', 'exec', 'verify-r1-refactor', '--'],
        )

    def test_management_calls_are_not_run_as_the_user(self) -> None:
        runner = FakeRunner()
        _run(runner, user='gate', egress=('pypi.org',))
        managed = [c for c in runner.calls if c[1] != 'exec']
        self.assertTrue(managed)
        self.assertNotIn('-u', [arg for call in managed for arg in call])


class TestAUserTheSandboxCannotRunAs(unittest.TestCase):
    """
    ``sbx exec -u`` failing before the setup marker is the gate's own
    setup failing, never the branch: a writer must not be re-driven
    over it.

    Modelled on sbx itself: for a user it cannot find, ``sbx exec -u``
    prints ``user <name> not found`` and exits 0. Only the missing
    marker tells this apart from a pass.
    """

    def _failed(self) -> VerifyError:
        runner = FakeRunner(
            [FakeProc(0), FakeProc(0, '', 'user gate not found')],
            emit_marker=False,
        )
        with self.assertRaises(VerifyError) as caught:
            _run(runner, user='gate')
        return caught.exception

    def test_it_is_infrastructure_not_a_verdict(self) -> None:
        self.assertIn('never reached', str(self._failed()))

    def test_it_names_the_user(self) -> None:
        self.assertIn("running as 'gate'", str(self._failed()))

    def test_it_carries_what_sbx_said(self) -> None:
        self.assertIn('user gate not found', str(self._failed()))

    def test_the_sandbox_is_still_removed(self) -> None:
        runner = FakeRunner(
            [FakeProc(0), FakeProc(0, '', 'user gate not found')],
            emit_marker=False,
        )
        with self.assertRaises(VerifyError):
            _run(runner, user='gate')
        self.assertEqual(runner.verbs()[-1], 'rm')


if __name__ == '__main__':
    unittest.main()
