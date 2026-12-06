"""One subfolder per user in the budget's folder."""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest

from sbx_omnigent.vm_budget import folders, record
from sbx_omnigent.vm_budget.folders import Filed
from sbx_omnigent.vm_budget.record import Budget, BudgetError

ME = os.geteuid()

#: A uid that owns nothing here: another project's runner.
OTHER = ME + 1


def _names(path: str, uid: int) -> dict[str, str]:
    """A reader that lists a subfolder's files, for read_every."""
    return {name: f'{uid}:{name}' for name in sorted(os.listdir(path))}


class _Case(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix='vm-folders-')
        self.addCleanup(shutil.rmtree, self.root, True)
        record.publish(self.root, Budget(budget=1, session_vm=1))
        self.top = os.path.join(self.root, record.FOLDER)


class TestOwn(_Case):
    def test_the_owner_makes_its_own_readable_by_the_group(self) -> None:
        path = folders.own(self.top, ME)
        self.assertEqual(path, os.path.join(self.top, str(ME)))
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o750)

    def test_it_keeps_the_setgid_bit_it_inherits(self) -> None:
        # Records made in it then carry the group runners read through.
        os.chmod(self.top, 0o2750)
        path = folders.own(self.top, ME)
        self.assertEqual(os.stat(path).st_mode & 0o7777, 0o2750)

    def test_it_is_made_once_and_found_again(self) -> None:
        self.assertEqual(folders.own(self.top, ME), folders.own(self.top, ME))

    def test_another_user_cannot_make_one(self) -> None:
        with self.assertRaises(BudgetError) as caught:
            folders.own(self.top, OTHER)
        self.assertIn(f'owned by uid {OTHER}', str(caught.exception))
        self.assertFalse(os.path.exists(os.path.join(self.top, str(OTHER))))

    def test_one_owned_by_someone_else_is_refused(self) -> None:
        # Made by this user, but named for another.
        os.mkdir(os.path.join(self.top, str(OTHER)), 0o750)
        with self.assertRaises(BudgetError) as caught:
            folders.own(self.top, OTHER)
        self.assertIn(f'uid {ME} owns it', str(caught.exception))

    def test_one_others_can_write_is_refused(self) -> None:
        path = folders.own(self.top, ME)
        os.chmod(path, 0o770)
        with self.assertRaises(BudgetError) as caught:
            folders.own(self.top, ME)
        self.assertIn('chmod 750', str(caught.exception))

    def test_a_link_is_refused(self) -> None:
        real = os.path.join(self.root, 'real')
        os.mkdir(real, 0o750)
        os.symlink(real, os.path.join(self.top, str(ME)))
        with self.assertRaises(BudgetError):
            folders.own(self.top, ME)

    def test_a_file_is_refused(self) -> None:
        with open(os.path.join(self.top, str(ME)), 'w') as fh:
            fh.write('x')
        with self.assertRaises(BudgetError):
            folders.own(self.top, ME)


class TestReadEvery(_Case):
    def test_every_users_records_are_read(self) -> None:
        mine = folders.own(self.top, ME)
        open(os.path.join(mine, 'claim-a.json'), 'w').close()
        self.assertEqual(
            folders.read_every(self.top, _names),
            {Filed(ME, 'claim-a.json'): f'{ME}:claim-a.json'},
        )

    def test_files_at_the_top_are_not_a_users(self) -> None:
        folders.own(self.top, ME)
        self.assertEqual(folders.read_every(self.top, _names), {})

    def test_a_subfolder_named_for_another_uid_is_refused(self) -> None:
        os.mkdir(os.path.join(self.top, str(OTHER)), 0o750)
        with self.assertRaises(BudgetError):
            folders.read_every(self.top, _names)

    def test_names_that_are_not_a_uid_are_ignored(self) -> None:
        for name in ('01', '-1', 'abc', '1x'):
            os.mkdir(os.path.join(self.top, name), 0o750)
        self.assertEqual(folders.read_every(self.top, _names), {})

    def test_a_subfolder_it_cannot_read_names_the_group(self) -> None:
        def denied(path: str, uid: int) -> dict[str, str]:
            raise PermissionError(13, 'Permission denied', path)

        folders.own(self.top, ME)
        with self.assertRaises(BudgetError) as caught:
            folders.read_every(self.top, denied)
        self.assertIn("budget folder's group", str(caught.exception))


class TestSplit(unittest.TestCase):
    def live(self, _filed: Filed, record: str) -> bool:
        return record == 'up'

    def test_live_records_of_every_user_are_kept(self) -> None:
        held = {Filed(ME, 'a'): 'up', Filed(OTHER, 'b'): 'up'}
        self.assertEqual(folders.split(held, ME, self.live), (held, []))

    def test_this_users_ended_records_are_to_be_removed(self) -> None:
        held = {Filed(ME, 'a'): 'gone', Filed(ME, 'b'): 'up'}
        kept, ended = folders.split(held, ME, self.live)
        self.assertEqual(kept, {Filed(ME, 'b'): 'up'})
        self.assertEqual(ended, ['a'])

    def test_another_users_ended_records_are_dropped_not_removed(
        self,
    ) -> None:
        held = {Filed(OTHER, 'a'): 'gone'}
        self.assertEqual(folders.split(held, ME, self.live), ({}, []))


class TestRemoveFlat(_Case):
    def test_records_of_the_old_layout_are_removed(self) -> None:
        old = (
            'claim-0123456789abcdef.json', 'vm-box.json',
            'disk-0123456789abcdef.json', '.staged-x1',
        )
        for name in old:
            open(os.path.join(self.top, name), 'w').close()
        self.assertEqual(sorted(folders.remove_flat(self.top)), sorted(old))
        self.assertEqual(os.listdir(self.top), [record.RECORD])

    def test_the_budget_and_subfolders_stay(self) -> None:
        mine = folders.own(self.top, ME)
        open(os.path.join(mine, 'vm-box.json'), 'w').close()
        self.assertEqual(folders.remove_flat(self.top), [])
        self.assertEqual(os.listdir(mine), ['vm-box.json'])


if __name__ == '__main__':
    unittest.main()
