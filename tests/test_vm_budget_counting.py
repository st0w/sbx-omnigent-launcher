"""What every VM lease holds, with what has ended left out."""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest

from sbx_omnigent.vm_budget import counting, folders, leases, record
from sbx_omnigent.vm_budget.leases import Lease
from sbx_omnigent.vm_budget.listing import Listing
from sbx_omnigent.vm_budget.owner import Owner
from sbx_omnigent.vm_budget.record import Budget
from sbx_omnigent.vm_budget.sizes import GIB
from tests.support.vm_host import mine

ME = Owner(pid=100, start=1)
OTHER = Owner(pid=200, start=1)


class _WithFolder(unittest.TestCase):
    """This user's subfolder of a published budget."""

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


class TestHeldBeside(_WithFolder):
    def list(self) -> Listing:
        self.listings += 1
        return mine(*self.listed)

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


class TestAListingNamesItsUser(_WithFolder):
    """
    A runner that does not run sbx gets the server's listing from the
    sbx service. It may end only the leases of the user it lists.
    """

    def held_as(self, reader: int, listing: Listing) -> tuple[int, int] | None:
        return counting.held_beside(
            self.top, uid=reader, need=4 * GIB, budget=8 * GIB,
            listed=lambda: listing, alive=lambda _who, _uid: True,
        )

    def test_another_users_listing_ends_that_users_vm(self) -> None:
        self.vm('a')
        self.vm('b')
        held = self.held_as(self.uid + 1, Listing(self.uid, frozenset({'b'})))
        self.assertIsNone(held)

    def test_it_never_removes_that_users_lease(self) -> None:
        self.vm('a')
        self.vm('b')
        self.held_as(self.uid + 1, Listing(self.uid, frozenset({'b'})))
        self.assertEqual(
            sorted(os.listdir(self.folder)), ['vm-a.json', 'vm-b.json']
        )

    def test_a_listing_of_another_user_ends_nothing(self) -> None:
        self.vm('a')
        self.vm('b')
        held = self.held_as(self.uid, Listing(self.uid + 1, frozenset()))
        self.assertEqual(held, (8 * GIB, 2))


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
