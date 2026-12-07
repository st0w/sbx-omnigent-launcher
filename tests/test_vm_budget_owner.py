"""Which process holds a lease, and whether it still runs."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest

from pydantic import ValidationError

from sbx_omnigent.vm_budget import owner
from sbx_omnigent.vm_budget.owner import Owner
from sbx_omnigent.vm_budget.record import BudgetError

ME = os.geteuid()

#: A uid that runs nothing here: another project's runner.
OTHER = ME + 1


def _stat(pid: int, comm: str, start: int) -> str:
    """A ``/proc/<pid>/stat`` line with *start* in field 22."""
    after = ['S'] + ['0'] * 18 + [str(start)] + ['0'] * 10
    return f'{pid} ({comm}) ' + ' '.join(after) + '\n'


class TestStartTime(unittest.TestCase):
    def setUp(self) -> None:
        self.proc = tempfile.mkdtemp(prefix='proc-')
        self.addCleanup(shutil.rmtree, self.proc, True)

    def _write(self, pid: int, text: str) -> None:
        os.makedirs(os.path.join(self.proc, str(pid)))
        with open(os.path.join(self.proc, str(pid), 'stat'), 'w') as fh:
            fh.write(text)

    def test_field_22(self) -> None:
        self._write(7, _stat(7, 'python3', 4242))
        self.assertEqual(owner.start_time(7, self.proc), 4242)

    def test_a_name_with_spaces_and_parentheses(self) -> None:
        self._write(7, _stat(7, 'a) (b c', 99))
        self.assertEqual(owner.start_time(7, self.proc), 99)

    def test_no_such_process(self) -> None:
        self.assertIsNone(owner.start_time(7, self.proc))

    def test_a_record_too_short(self) -> None:
        self._write(7, '7 (x) S 1 2\n')
        self.assertIsNone(owner.start_time(7, self.proc))


class TestAlive(unittest.TestCase):
    def test_this_process_is_alive(self) -> None:
        self.assertTrue(owner.alive(owner.current(), ME))

    def test_a_reused_pid_is_not_the_same_process(self) -> None:
        me = owner.current()
        self.assertFalse(
            owner.alive(Owner(pid=me.pid, start=me.start + 1), ME)
        )

    def test_a_process_of_another_user_is_not_that_records(self) -> None:
        # A record filed under one uid cannot live on another user's
        # process, such as one that never ends.
        self.assertFalse(owner.alive(owner.current(), OTHER))

    def test_a_process_that_exited_is_not_alive(self) -> None:
        # The child names itself as a lease would, then exits.
        child = subprocess.run(
            [
                sys.executable, '-c',
                'from sbx_omnigent.vm_budget import owner; '
                'print(owner.current().model_dump_json())',
            ],
            capture_output=True, text=True, check=True,
        )
        gone = Owner.model_validate_json(child.stdout)
        self.assertFalse(owner.alive(gone, ME))


class _FakeProc(unittest.TestCase):
    """A ``/proc`` of processes written by the test."""

    def setUp(self) -> None:
        self.proc = tempfile.mkdtemp(prefix='proc-')
        self.addCleanup(shutil.rmtree, self.proc, True)

    def process(self, pid: int, start: int, uid: int) -> Owner:
        folder = os.path.join(self.proc, str(pid))
        os.makedirs(folder)
        with open(os.path.join(folder, 'stat'), 'w') as fh:
            fh.write(_stat(pid, 'python3', start))
        with open(os.path.join(folder, 'status'), 'w') as fh:
            fh.write(
                f'Name:\tpython3\nUid:\t{uid + 5}\t{uid}\t{uid}\t{uid}\n'
            )
        return Owner(pid=pid, start=start)


class TestAliveAcrossUsers(_FakeProc):
    def test_the_effective_uid_decides(self) -> None:
        self.process(1, 1, 0)
        who = self.process(7, 50, OTHER)
        self.assertTrue(owner.alive(who, OTHER, proc=self.proc))
        self.assertFalse(owner.alive(who, OTHER + 5, proc=self.proc))

    def test_a_status_with_no_uid_is_not_alive(self) -> None:
        self.process(1, 1, 0)
        who = self.process(7, 50, OTHER)
        with open(os.path.join(self.proc, '7', 'status'), 'w') as fh:
            fh.write('Name:\tpython3\n')
        self.assertFalse(owner.alive(who, OTHER, proc=self.proc))

    def test_hidden_processes_of_others_are_refused(self) -> None:
        # With hidepid or ProtectProc, every other user's process looks
        # ended: their records would stop being counted.
        who = self.process(7, 50, OTHER)
        with self.assertRaises(BudgetError) as caught:
            owner.alive(who, OTHER, proc=self.proc)
        self.assertIn('hidepid', str(caught.exception))

    def test_this_users_own_records_need_no_view_of_others(self) -> None:
        who = self.process(7, 50, ME)
        self.assertTrue(owner.alive(who, ME, proc=self.proc))


class TestOwnerModel(unittest.TestCase):
    def test_a_bad_identity_is_refused(self) -> None:
        for raw in (
            {'pid': 0, 'start': 1},
            {'pid': '5', 'start': 1},
            {'pid': 5, 'start': -1},
            {'pid': 5},
            {'pid': 5, 'start': 1, 'extra': 1},
        ):
            with self.subTest(raw=raw):
                with self.assertRaises(ValidationError):
                    Owner.model_validate(raw)


if __name__ == '__main__':
    unittest.main()
