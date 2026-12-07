"""Disk each run sets aside, counted against every other run's."""

from __future__ import annotations

import fcntl
import json
import os
import shutil
import tempfile
import unittest
from collections.abc import Callable

from sbx_omnigent.vm_budget import disk, folders, leases, lock, record
from sbx_omnigent.vm_budget.disk import (
    DiskReservations,
    DiskShort,
    Reservation,
)
from sbx_omnigent.vm_budget.owner import Owner
from sbx_omnigent.vm_budget.record import Budget, BudgetError
from sbx_omnigent.vm_budget.sizes import GIB

ME = Owner(pid=100, start=1)
OTHER = Owner(pid=200, start=1)
GONE = Owner(pid=300, start=1)
GB = 1_000_000_000


class _Case(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix='vm-disk-')
        self.addCleanup(shutil.rmtree, self.root, True)
        record.publish(self.root, Budget(budget=8 * GIB, session_vm=GIB))
        self.top = os.path.join(self.root, record.FOLDER)
        self.folder = folders.own(self.top, os.geteuid())
        self.running = {ME, OTHER}

    def reservations(self, me: Owner = ME) -> DiskReservations:
        return DiskReservations(
            self.root, alive=lambda who, _uid: who in self.running, me=me
        )

    def held(self) -> dict[str, Reservation]:
        return disk.read_all(self.folder)

    def other(self, size: int, *, who: Owner = OTHER,
              run: str = 'other/r1') -> None:
        """Another run's reservation, written as that run would."""
        self.reservations(who).reserve(
            size, pipeline='other', run=run, free=None
        )

    def free(self, size: int) -> Callable[[], int]:
        return lambda: size


class TestReserve(_Case):
    def test_a_run_that_fits_is_recorded(self) -> None:
        self.reservations().reserve(
            20 * GB, pipeline='app', run='r1', free=self.free(100 * GB)
        )
        (held,) = self.held().values()
        self.assertEqual(
            (held.size, held.owner, held.pipeline, held.run),
            (20 * GB, ME, 'app', 'r1'),
        )

    def test_space_another_run_set_aside_is_not_free(self) -> None:
        self.other(30 * GB)
        with self.assertRaises(DiskShort) as caught:
            self.reservations().reserve(
                20 * GB, pipeline='app', run='r1', free=self.free(40 * GB)
            )
        self.assertEqual(caught.exception.free, 40 * GB)
        self.assertEqual(
            [r.run for r in caught.exception.others], ['other/r1']
        )
        self.assertEqual(len(self.held()), 1)  # nothing written

    def test_it_fits_beside_another_run_when_there_is_room(self) -> None:
        self.other(30 * GB)
        self.reservations().reserve(
            20 * GB, pipeline='app', run='r1', free=self.free(50 * GB)
        )
        self.assertEqual(len(self.held()), 2)

    def test_headroom_is_kept_once_not_per_run(self) -> None:
        self.other(30 * GB)
        reserve = self.reservations().reserve
        with self.assertRaises(DiskShort):
            reserve(20 * GB, pipeline='app', run='r1',
                    free=self.free(54 * GB), headroom=5 * GB)
        reserve(20 * GB, pipeline='app', run='r1',
                free=self.free(55 * GB), headroom=5 * GB)

    def test_a_reservation_whose_run_ended_is_dropped(self) -> None:
        self.other(30 * GB, who=GONE)
        self.reservations().reserve(
            20 * GB, pipeline='app', run='r1', free=self.free(20 * GB)
        )
        self.assertEqual([r.run for r in self.held().values()], ['r1'])

    def test_with_no_check_it_is_recorded_without_measuring(self) -> None:
        self.other(30 * GB)
        self.reservations().reserve(
            20 * GB, pipeline='app', run='r1', free=None
        )
        self.assertEqual(len(self.held()), 2)

    def test_free_space_is_measured_with_the_lock_held(self) -> None:
        # Two runs starting together must not both see the same space.
        def free() -> int:
            fd = os.open(os.path.join(self.top, lock.LOCK), os.O_RDWR)
            try:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally:
                os.close(fd)
            return 100 * GB

        self.reservations().reserve(
            GB, pipeline='app', run='r1', free=free
        )

    def test_each_reservation_has_its_own_file(self) -> None:
        mine = self.reservations()
        mine.reserve(GB, pipeline='app', run='r1', free=None)
        mine.reserve(GB, pipeline='app', run='r2', free=None)
        self.assertEqual(len(self.held()), 2)

    def test_a_negative_size_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            self.reservations().reserve(
                -1, pipeline='app', run='r1', free=None
            )
        self.assertEqual(self.held(), {})

    def test_a_missing_budget_folder_is_refused(self) -> None:
        shutil.rmtree(self.top)
        with self.assertRaises(BudgetError):
            self.reservations().reserve(
                GB, pipeline='app', run='r1', free=None
            )


class TestRelease(_Case):
    def test_it_removes_only_this_objects_reservations(self) -> None:
        self.other(30 * GB)
        mine = self.reservations()
        mine.reserve(GB, pipeline='app', run='r1', free=None)
        mine.release()
        self.assertEqual([r.run for r in self.held().values()], ['other/r1'])

    def test_with_nothing_reserved_it_touches_nothing(self) -> None:
        shutil.rmtree(self.root)
        self.reservations().release()  # no folder, and no error

    def test_it_never_raises_when_the_folder_is_gone(self) -> None:
        mine = self.reservations()
        mine.reserve(GB, pipeline='app', run='r1', free=None)
        shutil.rmtree(self.top)
        with self.assertLogs('sbx_omnigent.vm_budget.disk', 'WARNING'):
            mine.release()

    def test_a_second_release_does_nothing(self) -> None:
        mine = self.reservations()
        mine.reserve(GB, pipeline='app', run='r1', free=None)
        mine.release()
        self.other(GB)
        mine.release()
        self.assertEqual(len(self.held()), 1)


class TestReadAll(_Case):
    def write(self, text: str) -> None:
        path = os.path.join(self.folder, 'disk-0123456789abcdef.json')
        with open(path, 'w', encoding='utf-8') as fh:
            fh.write(text)

    def test_a_reservation_it_cannot_read_is_never_skipped(self) -> None:
        self.write('not json')
        with self.assertRaises(BudgetError):
            disk.read_all(self.folder)

    def test_a_run_name_with_a_control_character_is_refused(self) -> None:
        self.write(json.dumps({
            'size': GB, 'owner': {'pid': 1, 'start': 1},
            'pipeline': 'app', 'run': 'r1\x1b[2J',
        }))
        with self.assertRaises(BudgetError):
            disk.read_all(self.folder)

    def test_an_unknown_key_is_refused(self) -> None:
        self.write(json.dumps({
            'size': GB, 'owner': {'pid': 1, 'start': 1},
            'pipeline': 'app', 'run': 'r1', 'extra': True,
        }))
        with self.assertRaises(BudgetError):
            disk.read_all(self.folder)

    def test_a_size_given_as_text_is_refused(self) -> None:
        self.write(json.dumps({
            'size': '5', 'owner': {'pid': 1, 'start': 1},
            'pipeline': 'app', 'run': 'r1',
        }))
        with self.assertRaises(BudgetError):
            disk.read_all(self.folder)

    def test_a_linked_reservation_is_not_followed(self) -> None:
        target = os.path.join(self.root, 'elsewhere.json')
        with open(target, 'w', encoding='utf-8') as fh:
            fh.write('{}')
        os.symlink(
            target, os.path.join(self.folder, 'disk-0123456789abcdef.json')
        )
        with self.assertRaises(BudgetError):
            disk.read_all(self.folder)

    def test_the_vm_lease_reader_skips_reservations(self) -> None:
        self.reservations().reserve(GB, pipeline='app', run='r1', free=None)
        self.assertEqual(leases.read_all(self.folder), {})

    def test_vm_leases_are_not_read_as_reservations(self) -> None:
        leases.write(self.folder, leases.vm_file('a'), leases.Lease(
            memory=GIB, owner=ME, sandbox='a',
        ))
        self.assertEqual(self.held(), {})


if __name__ == '__main__':
    unittest.main()
