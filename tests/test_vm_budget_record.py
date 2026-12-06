"""The budget the server publishes, and the folder it lives in."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest

from sbx_omnigent.vm_budget import record
from sbx_omnigent.vm_budget.record import Budget, BudgetError
from sbx_omnigent.vm_budget.sizes import GIB

#: A uid that owns nothing here: another project's runner.
OTHER = os.geteuid() + 1


class TestForServer(unittest.TestCase):
    def test_the_host_less_the_reserve(self) -> None:
        budget = record.for_server(host=64 * GIB, reserve='10g', memory='6g')
        self.assertEqual(budget.budget, 54 * GIB)
        self.assertEqual(budget.session_vm, 6 * GIB)

    def test_no_reserve_keeps_back_the_default(self) -> None:
        budget = record.for_server(host=64 * GIB, reserve=None, memory='6g')
        self.assertEqual(budget.budget, 56 * GIB)

    def test_no_memory_charges_sbx_default(self) -> None:
        budget = record.for_server(host=64 * GIB, reserve='8g', memory=None)
        self.assertEqual(budget.session_vm, 32 * GIB)

    def test_a_budget_that_holds_no_vm_is_refused(self) -> None:
        with self.assertRaises(ValueError) as caught:
            record.for_server(host=12 * GIB, reserve='8g', memory='6g')
        self.assertIn('vm_memory_reserve', str(caught.exception))

    def test_a_reserve_above_the_host_is_refused(self) -> None:
        with self.assertRaises(ValueError) as caught:
            record.for_server(host=8 * GIB, reserve='16g', memory='1g')
        self.assertIn('0.0 GiB', str(caught.exception))

    def test_a_reserve_it_cannot_read_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            record.for_server(host=64 * GIB, reserve='8', memory='6g')


class TestPublishAndRead(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix='vm-budget-')
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = os.path.join(self.tmp, 'wt')

    def _path(self) -> str:
        return os.path.join(self.root, record.FOLDER, record.RECORD)

    def test_what_is_published_is_read_back(self) -> None:
        budget = Budget(budget=50 * GIB, session_vm=6 * GIB)
        record.publish(self.root, budget)
        self.assertEqual(record.read(self.root), budget)

    def test_the_folder_and_record_are_readable_by_the_group(self) -> None:
        # Runners of other users read them through the folder's group.
        record.publish(self.root, Budget(budget=1, session_vm=1))
        folder = os.path.join(self.root, record.FOLDER)
        self.assertEqual(os.stat(folder).st_mode & 0o777, 0o750)
        self.assertEqual(os.stat(self._path()).st_mode & 0o777, 0o640)

    def test_another_user_reads_what_the_server_published(self) -> None:
        budget = Budget(budget=50 * GIB, session_vm=6 * GIB)
        record.publish(self.root, budget)
        os.chmod(self.root, 0o755)
        self.assertEqual(record.read(self.root, uid=OTHER), budget)

    def test_another_user_refuses_a_root_others_can_write(self) -> None:
        # Anyone who can write the worktree root could have made the
        # folder in the server's place.
        record.publish(self.root, Budget(budget=1, session_vm=1))
        os.chmod(self.root, 0o775)
        with self.assertRaises(BudgetError) as caught:
            record.read(self.root, uid=OTHER)
        self.assertIn('writable by no one else', str(caught.exception))

    def test_none_published_says_to_restart_the_server(self) -> None:
        os.makedirs(os.path.join(self.root, record.FOLDER), 0o700)
        with self.assertRaises(BudgetError) as caught:
            record.read(self.root)
        self.assertIn('Restart the server', str(caught.exception))

    def test_no_folder_says_to_restart_the_server(self) -> None:
        with self.assertRaises(BudgetError) as caught:
            record.read(self.root)
        self.assertIn('Restart the server', str(caught.exception))

    def _write(self, raw: object) -> None:
        record.publish(self.root, Budget(budget=1, session_vm=1))
        with open(self._path(), 'w', encoding='utf-8') as fh:
            fh.write(raw if isinstance(raw, str) else json.dumps(raw))

    def test_a_record_it_cannot_read_is_refused(self) -> None:
        bad = (
            'not json',
            {'version': 2, 'budget': 1, 'session_vm': 1},
            {'version': 1, 'budget': 0, 'session_vm': 1},
            {'version': 1, 'budget': True, 'session_vm': 1},
            {'version': 1, 'budget': '5', 'session_vm': 1},
            {'version': 1, 'budget': 1},
            {'version': 1, 'budget': 1, 'session_vm': 1, 'extra': 1},
            [1, 2],
        )
        for raw in bad:
            with self.subTest(raw=raw):
                self._write(raw)
                with self.assertRaises(BudgetError):
                    record.read(self.root)

    def test_a_record_that_is_a_link_is_refused(self) -> None:
        record.publish(self.root, Budget(budget=1, session_vm=1))
        elsewhere = os.path.join(self.tmp, 'elsewhere.json')
        os.replace(self._path(), elsewhere)
        os.symlink(elsewhere, self._path())
        with self.assertRaises(BudgetError):
            record.read(self.root)

    def test_a_folder_that_is_a_link_is_refused(self) -> None:
        real = os.path.join(self.tmp, 'real')
        os.makedirs(real, 0o700)
        os.makedirs(self.root)
        os.symlink(real, os.path.join(self.root, record.FOLDER))
        with self.assertRaises(BudgetError):
            record.publish(self.root, Budget(budget=1, session_vm=1))

    def test_a_folder_others_can_write_is_refused(self) -> None:
        folder = os.path.join(self.root, record.FOLDER)
        os.makedirs(folder)
        os.chmod(folder, 0o770)
        with self.assertRaises(BudgetError) as caught:
            record.read(self.root)
        self.assertIn('chmod 750', str(caught.exception))

    def test_a_folder_that_is_a_file_is_refused(self) -> None:
        os.makedirs(self.root)
        with open(os.path.join(self.root, record.FOLDER), 'w') as fh:
            fh.write('x')
        with self.assertRaises(BudgetError):
            record.read(self.root)



class TestMakeDir(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix='vm-make-dir-')
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.path = os.path.join(self.tmp, 'd')

    def test_the_mode_is_exact_whatever_the_umask(self) -> None:
        old = os.umask(0o077)
        try:
            record.make_dir(self.path, 0o750)
        finally:
            os.umask(old)
        self.assertEqual(os.stat(self.path).st_mode & 0o7777, 0o750)

    def test_an_inherited_setgid_bit_is_kept(self) -> None:
        os.chmod(self.tmp, 0o2750)
        record.make_dir(self.path, 0o750)
        self.assertEqual(os.stat(self.path).st_mode & 0o7777, 0o2750)

    def test_an_existing_folder_is_left_as_it_is(self) -> None:
        os.mkdir(self.path, 0o700)
        record.make_dir(self.path, 0o750)
        self.assertEqual(os.stat(self.path).st_mode & 0o7777, 0o700)


class TestReadRegular(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix='vm-regular-')
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.path = os.path.join(self.tmp, 'f.json')
        with open(self.path, 'w', encoding='utf-8') as fh:
            fh.write('{}')

    def test_a_file_of_the_expected_owner_is_read(self) -> None:
        self.assertEqual(
            record.read_regular(self.path, uid=os.geteuid()), '{}'
        )

    def test_a_file_of_another_owner_is_refused(self) -> None:
        with self.assertRaises(BudgetError) as caught:
            record.read_regular(self.path, uid=OTHER)
        self.assertIn(f'uid {OTHER}', str(caught.exception))


if __name__ == '__main__':
    unittest.main()
