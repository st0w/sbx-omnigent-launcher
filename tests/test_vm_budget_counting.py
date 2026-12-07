"""What every VM lease holds, with what has ended left out."""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest

from sbx_omnigent.vm_budget import counting, folders, leases, record
from sbx_omnigent.vm_budget.leases import Lease
from sbx_omnigent.vm_budget.owner import Owner
from sbx_omnigent.vm_budget.record import Budget
from sbx_omnigent.vm_budget.sizes import GIB

ME = Owner(pid=100, start=1)
OTHER = Owner(pid=200, start=1)


class TestHeldBeside(unittest.TestCase):
    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix='vm-counting-')
        self.addCleanup(shutil.rmtree, self.root, True)
        record.publish(self.root, Budget(budget=8 * GIB, session_vm=GIB))
        self.top = os.path.join(self.root, record.FOLDER)
        self.uid = os.geteuid()
        self.folder = folders.own(self.top, self.uid)
        self.listed: set[str] = set()
        self.listings = 0

    def vm(self, name: str) -> None:
        leases.write(self.folder, leases.vm_file(name), Lease(
            memory=4 * GIB, owner=ME, sandbox=name, created=True,
        ))

    def list(self) -> frozenset[str]:
        self.listings += 1
        return frozenset(self.listed)

    def held(self, need: int) -> tuple[int, int] | None:
        return counting.held_beside(
            self.top, uid=self.uid, need=need, budget=8 * GIB,
            listed=self.list, alive=lambda _who, _uid: True,
        )

    def test_what_fits_is_admitted_without_asking_sbx(self) -> None:
        self.vm('a')
        self.assertIsNone(self.held(4 * GIB))
        self.assertEqual(self.listings, 0)

    def test_what_does_not_fit_reports_what_is_held(self) -> None:
        self.vm('a')
        self.vm('b')
        self.listed.update({'a', 'b'})
        self.assertEqual(self.held(GIB), (8 * GIB, 2))

    def test_this_users_ended_lease_is_removed(self) -> None:
        self.vm('a')
        self.vm('b')
        self.listed.add('a')
        self.assertIsNone(self.held(4 * GIB))
        self.assertEqual(sorted(os.listdir(self.folder)), ['vm-a.json'])


class TestLeasesOfAnotherUser(unittest.TestCase):
    """sbx lists only the caller's sandboxes, so another user's VMs
    count for as long as they may be up."""

    def lease(self, *, sandbox: str | None, created: bool) -> Lease:
        return Lease(memory=GIB, owner=OTHER, sandbox=sandbox,
                     created=created)

    def test_a_created_vm_counts_whatever_the_listing(self) -> None:
        lease = self.lease(sandbox='a', created=True)
        self.assertTrue(leases.live(lease, None, lambda _who: False))

    def test_a_vm_being_created_counts_while_its_process_runs(self) -> None:
        lease = self.lease(sandbox='a', created=False)
        self.assertTrue(leases.live(lease, None, lambda _who: True))
        self.assertFalse(leases.live(lease, None, lambda _who: False))

    def test_a_claim_counts_while_its_process_runs(self) -> None:
        lease = self.lease(sandbox=None, created=False)
        self.assertTrue(leases.live(lease, None, lambda _who: True))
        self.assertFalse(leases.live(lease, None, lambda _who: False))


if __name__ == '__main__':
    unittest.main()
