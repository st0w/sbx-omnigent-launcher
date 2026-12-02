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
        self.assertTrue(owner.alive(owner.current()))

    def test_a_reused_pid_is_not_the_same_process(self) -> None:
        me = owner.current()
        self.assertFalse(
            owner.alive(Owner(pid=me.pid, start=me.start + 1))
        )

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
        self.assertFalse(owner.alive(gone))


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
