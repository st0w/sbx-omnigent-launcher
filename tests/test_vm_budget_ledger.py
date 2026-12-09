"""Admitting VMs against the host-wide budget."""

from __future__ import annotations

import fcntl
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from collections.abc import Callable

from sbx_omnigent.vm_budget import folders, leases, record
from sbx_omnigent.vm_budget import ledger as ledger_mod
from sbx_omnigent.vm_budget.leases import Lease
from sbx_omnigent.vm_budget.ledger import BudgetFull, Ledger
from sbx_omnigent.vm_budget.listing import Listing
from sbx_omnigent.vm_budget.owner import Owner
from sbx_omnigent.vm_budget.record import Budget, BudgetError
from sbx_omnigent.vm_budget.sizes import GIB
from tests.support.vm_host import mine

ME = Owner(pid=100, start=1)
OTHER = Owner(pid=200, start=1)
W = '/wt/run/nodes/build'


class _Host:
    """sbx's listing, the running processes, and the clock, faked."""

    def __init__(self) -> None:
        self.listed: set[str] = set()
        self.running = {ME, OTHER}
        self.now = 0.0
        self.slept = 0
        self.on_sleep: Callable[[int], None] = lambda _n: None
        self.said: list[str] = []
        self.listings = 0
        self.broken = False

    def list(self) -> Listing:
        self.listings += 1
        if self.broken:
            raise BudgetError('cannot list sandboxes')
        return mine(*self.listed)

    def sleep(self, seconds: float) -> None:
        self.slept += 1
        self.now += seconds
        self.on_sleep(self.slept)


class _Case(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix='vm-ledger-')
        self.addCleanup(shutil.rmtree, self.root, True)
        # Room for three session VMs.
        record.publish(self.root, Budget(budget=12 * GIB, session_vm=4 * GIB))
        self.top = os.path.join(self.root, record.FOLDER)
        self.folder = folders.own(self.top, os.geteuid())
        self.host = _Host()

    def ledger(self, me: Owner = ME) -> Ledger:
        return Ledger(
            self.root,
            listed=self.host.list,
            alive=lambda who, _uid: who in self.host.running,
            me=me,
            sleep=self.host.sleep,
            clock=lambda: self.host.now,
            say=self.host.said.append,
        )

    def held(self) -> dict[str, Lease]:
        return leases.read_all(self.folder)

    def vm(self, name: str, *, created: bool = True,
           who: Owner = ME) -> None:
        """A VM's lease, and sbx listing it once it is created."""
        leases.write(self.folder, leases.vm_file(name), Lease(
            memory=4 * GIB, owner=who, sandbox=name, created=created,
        ))
        if created:
            self.host.listed.add(name)

    def full(self) -> None:
        for name in ('a', 'b', 'c'):
            self.vm(name)


class TestAdmitted(_Case):
    def test_a_vm_that_fits_is_leased_then_marked_created(self) -> None:
        with self.ledger().admitted('a'):
            inside = self.held()['vm-a.json']
        self.assertFalse(inside.created)
        self.assertEqual(inside.memory, 4 * GIB)
        self.assertTrue(self.held()['vm-a.json'].created)

    def test_a_failed_create_gives_its_room_back(self) -> None:
        with self.assertRaises(RuntimeError):
            with self.ledger().admitted('a'):
                raise RuntimeError('sbx create failed')
        self.assertEqual(self.held(), {})

    def test_a_full_budget_waits_then_fails_after_its_limit(self) -> None:
        self.full()
        with self.assertRaises(BudgetFull) as caught:
            with self.ledger().admitted('d', wait_s=60):
                self.fail('admitted with no room')
        self.assertIn('after 60s', str(caught.exception))
        self.assertGreaterEqual(self.host.now, 60)
        self.assertIn('waits for memory', self.host.said[0])
        self.assertNotIn('vm-d.json', self.held())

    def test_room_freed_while_it_waits_admits_it(self) -> None:
        self.full()

        def free(count: int) -> None:
            if count == 2:
                self.host.listed.discard('a')

        self.host.on_sleep = free
        with self.ledger().admitted('d'):
            pass
        self.assertIn('vm-d.json', self.held())
        self.assertNotIn('vm-a.json', self.held())
        self.assertIn('admitted after', self.host.said[-1])

    def test_waiting_is_reported_again_only_now_and_then(self) -> None:
        self.full()
        self.host.on_sleep = (
            lambda n: self.host.listed.discard('a') if n == 100 else None
        )
        with self.ledger().admitted('d'):
            pass
        waits = [s for s in self.host.said if 'waits for memory' in s]
        self.assertEqual(len(waits), 2)  # at 0 s and after 300 s

    def test_a_vm_larger_than_the_budget_fails_at_once(self) -> None:
        with self.assertRaises(BudgetError) as caught:
            with self.ledger().admitted('big', memory=13 * GIB):
                self.fail('admitted')
        self.assertNotIsInstance(caught.exception, BudgetFull)
        self.assertEqual(self.host.slept, 0)

    def test_a_name_that_cannot_be_a_file_is_refused(self) -> None:
        for name in ('../x', '', 'a/b', '.hidden'):
            with self.subTest(name=name):
                with self.assertRaises(BudgetError):
                    with self.ledger().admitted(name):
                        self.fail('admitted')


class TestHeld(_Case):
    def test_a_vm_left_up_stays_charged_while_sbx_lists_it(self) -> None:
        with self.assertRaises(RuntimeError):
            with self.ledger().held('gate', memory='4g'):
                self.host.listed.add('gate')
                raise RuntimeError('rm failed')
        self.assertTrue(self.held()['vm-gate.json'].created)

    def test_a_size_it_cannot_read_is_refused(self) -> None:
        with self.assertRaises(BudgetError) as caught:
            with self.ledger().held('gate', memory='4 gigs'):
                self.fail('held')
        self.assertIn('cannot size sandbox gate', str(caught.exception))


class TestPruning(_Case):
    def test_a_vm_sbx_no_longer_lists_is_pruned(self) -> None:
        self.full()
        self.host.listed.discard('b')
        with self.ledger().admitted('d', wait_s=0):
            pass
        self.assertNotIn('vm-b.json', self.held())

    def test_a_vm_a_live_process_is_creating_is_kept(self) -> None:
        self.vm('a')
        self.vm('b')
        self.vm('c', created=False, who=OTHER)
        with self.assertRaises(BudgetFull):
            with self.ledger().admitted('d', wait_s=0):
                pass
        self.assertIn('vm-c.json', self.held())

    def test_a_vm_a_dead_process_was_creating_is_pruned(self) -> None:
        self.vm('a')
        self.vm('b')
        self.vm('c', created=False, who=OTHER)
        self.host.running.discard(OTHER)
        with self.ledger().admitted('d', wait_s=0):
            pass
        self.assertNotIn('vm-c.json', self.held())

    def test_sbx_is_not_asked_while_there_is_room(self) -> None:
        self.vm('a')
        with self.ledger().admitted('b', wait_s=0):
            pass
        self.assertEqual(self.host.listings, 0)

    def test_when_sbx_cannot_list_nothing_is_admitted(self) -> None:
        self.full()
        self.host.broken = True
        with self.assertRaises(BudgetError):
            with self.ledger().admitted('d', wait_s=0):
                self.fail('admitted')

    def test_a_lease_it_cannot_read_is_refused_not_skipped(self) -> None:
        with open(os.path.join(self.folder, 'vm-x.json'), 'w') as fh:
            fh.write('{"memory": "lots"}')
        with self.assertRaises(BudgetError) as caught:
            with self.ledger().admitted('a'):
                self.fail('admitted')
        self.assertIn('vm-x.json', str(caught.exception))

    def test_files_that_are_not_leases_are_ignored(self) -> None:
        for name in ('.staged-abc', 'notes.txt', 'vm-.json'):
            with open(os.path.join(self.folder, name), 'w') as fh:
                fh.write('junk')
        with self.ledger().admitted('a'):
            pass
        self.assertEqual(list(self.held()), ['vm-a.json'])


class TestClaims(_Case):
    def test_a_vm_takes_over_its_runners_claim_without_waiting(self) -> None:
        runner = self.ledger(OTHER)
        for _ in range(3):
            runner.claim(W)
        with self.ledger().admitted('a', worktree=W, wait_s=0):
            pass
        kinds = sorted(name.split('-')[0] for name in self.held())
        self.assertEqual(kinds, ['claim', 'claim', 'vm'])
        self.assertEqual(self.host.slept, 0)

    def test_claims_for_one_worktree_are_interchangeable(self) -> None:
        runner = self.ledger(OTHER)
        runner.claim(W)
        runner.claim(W)
        for name in ('r1', 'r2'):
            with self.ledger().admitted(name, worktree=W, wait_s=0):
                pass
        self.assertEqual(sorted(self.held()), ['vm-r1.json', 'vm-r2.json'])

    def test_a_claim_for_another_worktree_is_not_taken(self) -> None:
        runner = self.ledger(OTHER)
        for _ in range(3):
            runner.claim('/wt/run/nodes/other')
        with self.assertRaises(BudgetFull):
            with self.ledger().admitted('a', worktree=W, wait_s=0):
                pass

    def test_a_dead_runners_claim_is_pruned(self) -> None:
        runner = self.ledger(OTHER)
        for _ in range(3):
            runner.claim(W)
        self.host.running.discard(OTHER)
        self.ledger().claim('/wt/run/nodes/mine')
        self.assertEqual(len(self.held()), 1)

    def test_a_dead_runners_claim_is_not_taken_over(self) -> None:
        self.ledger(OTHER).claim(W)
        self.host.running.discard(OTHER)
        with self.ledger().admitted('a', worktree=W, wait_s=0):
            pass
        # Admitted on room of its own; the dead claim stays until room
        # runs short.
        self.assertEqual(len(self.held()), 2)

    def test_a_claim_waits_as_long_as_it_takes(self) -> None:
        self.full()
        self.host.on_sleep = (
            lambda n: self.host.listed.discard('a') if n == 50 else None
        )
        self.ledger().claim(W)
        self.assertEqual(self.host.slept, 50)

    def test_a_waiting_claim_is_told_how_long_with_the_lock_free(
        self,
    ) -> None:
        self.full()
        told: list[float] = []

        def waiting(waited: float) -> None:
            fd = os.open(os.path.join(self.top, 'lock'), os.O_RDWR)
            try:  # raises BlockingIOError while the ledger holds it
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally:
                os.close(fd)
            told.append(waited)
            if len(told) == 2:
                self.host.listed.discard('a')

        self.ledger().claim(W, waiting=waiting)
        self.assertEqual(told, [0.0, 5.0])

    def test_releasing_gives_back_only_this_process_claim(self) -> None:
        self.ledger(OTHER).claim(W)
        mine = self.ledger()
        mine.claim(W)
        self.assertTrue(mine.release_claim(W))
        self.assertFalse(mine.release_claim(W))
        (left,) = self.held().values()
        self.assertEqual(left.owner, OTHER)


class TestVmsTheServiceMakes(_Case):
    """A runner's claim for a VM the sbx service makes for it."""

    def test_the_service_takes_the_claim_without_waiting(self) -> None:
        runner = self.ledger(OTHER)
        with runner.claim_vm('box', memory='4g'):
            self.full_but_one()
            with self.ledger().made_for(os.geteuid(), 'box', memory='4g'):
                pass
        self.assertIn('vm-box.json', self.held())
        self.assertEqual(self.host.slept, 0)

    def test_the_vm_is_left_to_the_listing_once_made(self) -> None:
        with self.ledger(OTHER).claim_vm('box', memory='4g'):
            with self.ledger().made_for(os.geteuid(), 'box', memory='4g'):
                pass
        self.assertTrue(self.held()['vm-box.json'].created)

    def test_no_claim_is_refused_without_waiting(self) -> None:
        with self.assertRaisesRegex(BudgetError, 'no room was set aside'):
            with self.ledger().made_for(os.geteuid(), 'box', memory='4g'):
                pass
        self.assertEqual(self.held(), {})
        self.assertEqual(self.host.slept, 0)

    def test_a_claim_too_small_for_the_vm_is_refused(self) -> None:
        with self.ledger(OTHER).claim_vm('box', memory='1g'):
            with self.assertRaisesRegex(BudgetError, 'no room was set'):
                with self.ledger().made_for(
                    os.geteuid(), 'box', memory='4g'
                ):
                    pass

    def test_the_claim_is_removed_when_the_runner_is_done(self) -> None:
        with self.ledger(OTHER).claim_vm('box', memory='4g'):
            self.assertEqual(len(self.held()), 1)
        self.assertEqual(self.held(), {})

    def test_a_claim_waits_for_room(self) -> None:
        self.full()
        self.host.on_sleep = (
            lambda n: self.host.listed.discard('a') if n == 3 else None
        )
        with self.ledger(OTHER).claim_vm('box', memory='4g'):
            pass
        self.assertEqual(self.host.slept, 3)

    def test_a_size_it_cannot_read_is_refused(self) -> None:
        with self.assertRaisesRegex(BudgetError, 'cannot size sandbox box'):
            with self.ledger().claim_vm('box', memory='lots'):
                pass

    def full_but_one(self) -> None:
        for name in ('a', 'b'):
            self.vm(name)


class TestSettling(_Case):
    def test_a_lease_it_cannot_settle_does_not_fail_the_vm(self) -> None:
        with self.assertLogs(ledger_mod.__name__, 'WARNING') as logs:
            with self.ledger().admitted('a'):
                os.chmod(self.folder, 0o770)
        os.chmod(self.folder, 0o750)
        self.assertIn('could not settle', logs.output[0])


class TestAcrossThreadsAndProcesses(_Case):
    def test_concurrent_admissions_never_exceed_the_budget(self) -> None:
        names = [f'vm{i}' for i in range(10)]
        self.host.listed.update(names)  # nothing is ever pruned
        admitted: list[str] = []
        start = threading.Barrier(len(names))

        def admit(name: str) -> None:
            ledger = Ledger(self.root, listed=self.host.list, me=ME,
                            alive=lambda _who, _uid: True)
            start.wait()
            try:
                with ledger.admitted(name, wait_s=0):
                    admitted.append(name)
            except BudgetFull:
                pass

        threads = [threading.Thread(target=admit, args=(n,)) for n in names]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(admitted), 3)

    def test_a_crashed_processes_claim_is_freed(self) -> None:
        subprocess.run(
            [
                sys.executable, '-c',
                'import sys; '
                'from sbx_omnigent.vm_budget.ledger import Ledger; '
                'Ledger(sys.argv[1]).claim(sys.argv[2])',
                self.root, W,
            ],
            check=True,
        )
        ledger = Ledger(self.root, listed=self.host.list)
        self.host.listed.update({'a', 'b', 'c'})
        for name in ('a', 'b', 'c'):
            with ledger.admitted(name, wait_s=0):
                pass
        self.assertEqual(
            sorted(self.held()), ['vm-a.json', 'vm-b.json', 'vm-c.json']
        )


if __name__ == '__main__':
    unittest.main()
