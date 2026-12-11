"""A gate whose branch arrives as a tar, mounting nothing of the host.

Run: python -m unittest tests.test_verify_archive
"""

from __future__ import annotations

import unittest

from sbx_omnigent.verify import (
    BRANCH_ARCHIVE,
    LOCAL_WORKDIR,
    VerifyError,
    create_command,
    on_own_disk,
    run_verification,
)
from tests.support.verify import FakeProc, FakeRunner

_BOX = 'verify-alpha-app-r1-build-verify-3fa2c1'
_TAR = '/srv/scratch/.sbx-gate-x/branch.tar'


def _run(runner: FakeRunner, **kw: object) -> object:
    return run_verification(
        name=_BOX, archive=_TAR, script='make test', image='img:tag',
        run=runner, **kw,
    )


class TestTheSandbox(unittest.TestCase):
    def test_it_mounts_nothing_of_the_hosts(self) -> None:
        argv = create_command(_BOX, None, image='img:tag')
        self.assertEqual(argv[:4], ['sbx', 'create', 'shell', '--template'])

    def test_a_mounted_branch_is_still_mounted(self) -> None:
        argv = create_command(_BOX, '/wt/x', image='img:tag')
        self.assertEqual(argv[3], '/wt/x')

    def test_it_takes_a_workspace_or_an_archive(self) -> None:
        for kw in ({}, {'workspace': '/wt/x', 'archive': _TAR}):
            with self.subTest(kw=kw), self.assertRaises(ValueError):
                run_verification(
                    name=_BOX, script='true', image='img:tag',
                    run=FakeRunner(), **kw,
                )


class TestCopyingTheBranchIn(unittest.TestCase):
    def test_it_is_copied_in_after_scoping_and_before_any_step(self) -> None:
        runner = FakeRunner()
        _run(runner, egress=('pypi.org',))
        self.assertEqual(
            runner.verbs(), ['create', 'policy', 'cp', 'exec', 'exec', 'rm']
        )

    def test_the_tar_lands_where_the_steps_unpack_it(self) -> None:
        runner = FakeRunner()
        _run(runner)
        self.assertIn(['sbx', 'cp', _TAR, f'{_BOX}:{BRANCH_ARCHIVE}'],
                      runner.calls)

    def test_any_gate_user_can_read_it(self) -> None:
        runner = FakeRunner()
        _run(runner, user='gate')
        self.assertIn(
            ['sbx', 'exec', '-u', 'root', _BOX, '--',
             'chmod', '0644', BRANCH_ARCHIVE],
            runner.calls,
        )

    def test_a_failed_copy_is_the_gates_fault_and_removes_the_box(
        self,
    ) -> None:
        runner = FakeRunner([FakeProc(0), FakeProc(1, '', 'no space')])
        with self.assertRaises(VerifyError) as caught:
            _run(runner)
        self.assertIn('could not copy the branch', str(caught.exception))
        self.assertEqual(runner.calls[-1], ['sbx', 'rm', '--force', _BOX])

    def test_a_failed_chmod_is_the_gates_fault(self) -> None:
        runner = FakeRunner([FakeProc(0), FakeProc(0), FakeProc(1)])
        with self.assertRaises(VerifyError) as caught:
            _run(runner)
        self.assertIn('could not open the branch up', str(caught.exception))
        self.assertEqual(runner.verbs()[-1], 'rm')

    def test_the_outcome_is_the_steps(self) -> None:
        runner = FakeRunner(
            [FakeProc(0), FakeProc(0), FakeProc(0), FakeProc(2, 'red')]
        )
        outcome = _run(runner)
        self.assertEqual((outcome.ok, outcome.exit_code), (False, 2))


class TestEachStep(unittest.TestCase):
    def test_the_first_unpacks_the_tar_onto_the_sandboxs_disk(self) -> None:
        program = on_own_disk(None, 'make test')
        self.assertIn(
            f'tar -x --no-same-owner -f {BRANCH_ARCHIVE} '
            f'-C "$HOME"/{LOCAL_WORKDIR}',
            program,
        )
        self.assertNotIn('cp -a', program)

    def test_a_later_step_reuses_the_same_copy(self) -> None:
        program = on_own_disk(None, 'make test')
        self.assertIn(f'if [ ! -d "$HOME"/{LOCAL_WORKDIR} ]', program)
        self.assertIn(f'cd "$HOME"/{LOCAL_WORKDIR}\nmake test', program)

    def test_each_unpack_command_stops_the_step_on_failure(self) -> None:
        program = on_own_disk(None, 'make test')
        self.assertTrue(program.startswith('set -e\n'))
        self.assertNotIn('&&', program)

    def test_a_mounted_branch_is_copied_as_before(self) -> None:
        program = on_own_disk('/wt/x', 'make test')
        self.assertIn(f'cp -a /wt/x "$HOME"/{LOCAL_WORKDIR}', program)
        self.assertNotIn('tar', program)


if __name__ == '__main__':
    unittest.main()
