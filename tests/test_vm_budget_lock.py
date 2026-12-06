"""The one lock the budget's folder is read and written under."""

from __future__ import annotations

import fcntl
import os
import shutil
import tempfile
import unittest

from sbx_omnigent.vm_budget import lock, record
from sbx_omnigent.vm_budget.record import Budget, BudgetError
from sbx_omnigent.vm_budget.sizes import GIB

#: A uid that owns nothing here: another project's runner.
OTHER = os.geteuid() + 1


class TestLocked(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix='vm-lock-')
        self.addCleanup(shutil.rmtree, self.root, True)

    def publish(self) -> str:
        record.publish(self.root, Budget(budget=8 * GIB, session_vm=GIB))
        return os.path.join(self.root, record.FOLDER)

    def test_it_yields_the_budget_folder(self) -> None:
        folder = self.publish()
        with lock.locked(self.root) as held:
            self.assertEqual(held, folder)

    def test_no_other_holder_gets_it_while_it_is_held(self) -> None:
        folder = self.publish()
        with lock.locked(self.root):
            fd = os.open(os.path.join(folder, lock.LOCK), os.O_RDWR)
            try:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally:
                os.close(fd)

    def test_it_is_free_again_once_the_block_ends(self) -> None:
        folder = self.publish()
        with lock.locked(self.root):
            pass
        fd = os.open(os.path.join(folder, lock.LOCK), os.O_RDWR)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(fd)

    def test_it_is_free_again_when_the_block_raises(self) -> None:
        folder = self.publish()
        with self.assertRaises(RuntimeError):
            with lock.locked(self.root):
                raise RuntimeError('failed inside')
        fd = os.open(os.path.join(folder, lock.LOCK), os.O_RDWR)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(fd)

    def test_a_missing_folder_is_refused(self) -> None:
        with self.assertRaises(BudgetError):
            with lock.locked(self.root):
                self.fail('locked a folder that does not exist')

    def test_a_linked_lock_file_is_not_followed(self) -> None:
        folder = self.publish()
        target = os.path.join(self.root, 'elsewhere')
        with open(target, 'w', encoding='utf-8'):
            pass
        os.symlink(target, os.path.join(folder, lock.LOCK))
        with self.assertRaises(OSError):
            with lock.locked(self.root):
                self.fail('locked through a link')


    def test_the_lock_file_is_readable_by_the_group(self) -> None:
        folder = self.publish()
        with lock.locked(self.root):
            pass
        mode = os.stat(os.path.join(folder, lock.LOCK)).st_mode
        self.assertEqual(mode & 0o777, 0o640)

    def test_another_user_holds_it_through_a_read_only_open(self) -> None:
        # Runners of other users can read the lock file, not write it;
        # flock needs only an open file.
        folder = self.publish()
        with lock.locked(self.root):
            pass
        os.chmod(self.root, 0o755)
        with lock.locked(self.root, uid=OTHER) as held:
            self.assertEqual(held, folder)
            fd = os.open(os.path.join(folder, lock.LOCK), os.O_RDONLY)
            try:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally:
                os.close(fd)

    def test_another_user_never_makes_the_lock_file(self) -> None:
        self.publish()
        os.chmod(self.root, 0o755)
        with self.assertRaises(BudgetError) as caught:
            with lock.locked(self.root, uid=OTHER):
                self.fail('locked with no lock file')
        self.assertIn('Restart the server', str(caught.exception))


if __name__ == '__main__':
    unittest.main()
