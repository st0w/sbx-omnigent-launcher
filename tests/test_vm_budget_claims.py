"""Claims, and VMs taking them over across users."""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from unittest import mock

from sbx_omnigent.vm_budget import claims, counting, folders, leases, record
from sbx_omnigent.vm_budget.folders import Filed
from sbx_omnigent.vm_budget.leases import Lease, Taken
from sbx_omnigent.vm_budget.ledger import Ledger
from sbx_omnigent.vm_budget.owner import Owner
from sbx_omnigent.vm_budget.record import Budget
from sbx_omnigent.vm_budget.sizes import GIB
from tests.support.vm_host import mine

SERVER = 999
RUNNER = 1001
ME = Owner(pid=100, start=1)
W = '/wt/run/nodes/build'
CLAIM = 'claim-0123456789abcdef.json'


def _claim(worktree: str = W, who: Owner = ME) -> Lease:
    return Lease(memory=GIB, owner=who, worktree=worktree)


def _vm(took: Taken | None = None) -> Lease:
    return Lease(
        memory=GIB, owner=ME, sandbox='box', worktree=W, created=True,
        took=took,
    )


def _alive(_who: Owner, _uid: int) -> bool:
    return True


class TestSpent(unittest.TestCase):
    def test_a_claim_the_servers_vm_names_is_spent(self) -> None:
        held = {
            Filed(RUNNER, CLAIM): _claim(),
            Filed(SERVER, 'vm-box.json'): _vm(Taken(uid=RUNNER, name=CLAIM)),
        }
        self.assertEqual(
            claims.spent(held, SERVER), frozenset({Filed(RUNNER, CLAIM)})
        )

    def test_a_runner_cannot_spend_another_runners_claim(self) -> None:
        # Otherwise it could stop that claim being counted.
        held = {
            Filed(RUNNER, CLAIM): _claim(),
            Filed(RUNNER + 1, 'vm-box.json'):
                _vm(Taken(uid=RUNNER, name=CLAIM)),
        }
        self.assertEqual(claims.spent(held, SERVER), frozenset())


class TestPick(unittest.TestCase):
    def pick(self, held: dict[Filed, Lease], *, uid: int = SERVER,
             alive=_alive) -> Filed | None:
        return claims.pick(
            held, worktree=W, uid=uid, server=SERVER, alive=alive
        )

    def test_the_server_takes_a_runners_claim(self) -> None:
        held = {Filed(RUNNER, CLAIM): _claim()}
        self.assertEqual(self.pick(held), Filed(RUNNER, CLAIM))

    def test_a_runner_takes_no_other_users_claim(self) -> None:
        held = {Filed(RUNNER + 1, CLAIM): _claim()}
        self.assertIsNone(self.pick(held, uid=RUNNER))

    def test_a_spent_claim_is_not_taken_twice(self) -> None:
        held = {
            Filed(RUNNER, CLAIM): _claim(),
            Filed(SERVER, 'vm-box.json'): _vm(Taken(uid=RUNNER, name=CLAIM)),
        }
        self.assertIsNone(self.pick(held))

    def test_a_claim_for_another_worktree_is_not_taken(self) -> None:
        held = {Filed(RUNNER, CLAIM): _claim('/wt/other')}
        self.assertIsNone(self.pick(held))

    def test_liveness_is_judged_as_the_claims_user(self) -> None:
        asked: list[int] = []

        def alive(_who: Owner, uid: int) -> bool:
            asked.append(uid)
            return False

        held = {Filed(RUNNER, CLAIM): _claim()}
        self.assertIsNone(self.pick(held, alive=alive))
        self.assertEqual(asked, [RUNNER])


def _for_box(memory: int = GIB, who: Owner = ME) -> Lease:
    """A claim a runner set aside for a VM the sbx service makes."""
    return Lease(memory=memory, owner=who, vm='box')


class TestPickForTheService(unittest.TestCase):
    """The service's VM takes over only its caller's claim for it."""

    def pick(self, held: dict[Filed, Lease], *, memory: int = GIB,
             claimant: int = RUNNER, alive=_alive) -> Filed | None:
        return claims.pick_vm(
            held, sandbox='box', memory=memory, claimant=claimant,
            server=SERVER, alive=alive,
        )

    def test_the_callers_claim_for_the_sandbox_is_taken(self) -> None:
        held = {Filed(RUNNER, CLAIM): _for_box()}
        self.assertEqual(self.pick(held), Filed(RUNNER, CLAIM))

    def test_another_users_claim_is_not_taken(self) -> None:
        held = {Filed(RUNNER + 1, CLAIM): _for_box()}
        self.assertIsNone(self.pick(held))

    def test_a_claim_for_another_sandbox_is_not_taken(self) -> None:
        held = {Filed(RUNNER, CLAIM): Lease(memory=GIB, owner=ME, vm='b2')}
        self.assertIsNone(self.pick(held))

    def test_a_claim_smaller_than_the_vm_is_not_taken(self) -> None:
        # Otherwise the VM would hold more than was set aside, with no
        # wait for the rest.
        held = {Filed(RUNNER, CLAIM): _for_box()}
        self.assertIsNone(self.pick(held, memory=GIB + 1))

    def test_a_sessions_claim_is_not_taken(self) -> None:
        held = {Filed(RUNNER, CLAIM): _claim()}
        self.assertIsNone(self.pick(held))

    def test_a_spent_claim_is_not_taken_twice(self) -> None:
        held = {
            Filed(RUNNER, CLAIM): _for_box(),
            Filed(SERVER, 'vm-box.json'): _vm(Taken(uid=RUNNER, name=CLAIM)),
        }
        self.assertIsNone(self.pick(held))

    def test_a_dead_runners_claim_is_not_taken(self) -> None:
        held = {Filed(RUNNER, CLAIM): _for_box()}
        self.assertIsNone(self.pick(held, alive=lambda _w, _u: False))

    def test_a_session_vm_takes_no_claim_set_aside_for_the_service(
        self,
    ) -> None:
        held = {Filed(RUNNER, CLAIM): Lease(
            memory=GIB, owner=ME, worktree=W, vm='box',
        )}
        self.assertIsNone(claims.pick(
            held, worktree=W, uid=SERVER, server=SERVER, alive=_alive,
        ))


class _OnDisk(unittest.TestCase):
    """One user, who owns the folder: the server and its runner."""

    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix='vm-claims-')
        self.addCleanup(shutil.rmtree, self.root, True)
        record.publish(self.root, Budget(budget=2 * GIB, session_vm=GIB))
        self.top = os.path.join(self.root, record.FOLDER)
        self.uid = os.geteuid()
        self.folder = folders.own(self.top, self.uid)

    def write(self, name: str, lease: Lease) -> None:
        leases.write(self.folder, name, lease)

    def names(self) -> list[str]:
        return sorted(leases.read_all(self.folder))


class TestSpentOnDisk(_OnDisk):
    def spend(self) -> None:
        self.write(CLAIM, _claim())
        self.write('vm-box.json', _vm(Taken(uid=self.uid, name=CLAIM)))

    def test_a_spent_claim_is_not_charged(self) -> None:
        self.spend()
        held = counting.held_beside(
            self.top, uid=self.uid, need=GIB, budget=2 * GIB,
            listed=lambda: mine('box'), alive=_alive,
        )
        self.assertIsNone(held)
        self.assertEqual(self.names(), ['vm-box.json'])

    def test_giving_back_removes_spent_claims(self) -> None:
        self.spend()
        given = claims.give_back(self.top, uid=self.uid, worktree=W, me=ME)
        self.assertFalse(given)
        self.assertEqual(self.names(), ['vm-box.json'])

    def test_giving_back_removes_one_claim_no_vm_took(self) -> None:
        self.write(CLAIM, _claim())
        self.write('claim-fedcba9876543210.json', _claim())
        given = claims.give_back(self.top, uid=self.uid, worktree=W, me=ME)
        self.assertTrue(given)
        self.assertEqual(len(self.names()), 1)


class TestTakingAnotherUsersClaim(_OnDisk):
    def test_the_vms_lease_names_the_claim_until_it_ends(self) -> None:
        # Marking the VM created must not drop the claim's name, or the
        # claim would count again beside the VM.
        ledger = Ledger(
            self.root, listed=mine, alive=_alive, me=ME,
            sleep=lambda _s: None,
        )
        found = Filed(RUNNER, CLAIM)
        with mock.patch.object(claims, 'pick', return_value=found):
            with ledger.admitted('box', worktree=W, wait_s=0):
                pass
        lease = leases.read_all(self.folder)['vm-box.json']
        self.assertTrue(lease.created)
        self.assertEqual(lease.took, Taken(uid=RUNNER, name=CLAIM))


class TestTakingAClaimForTheService(_OnDisk):
    """One user on disk: the service and its caller share the uid."""

    def lease(self) -> Lease:
        return Lease(memory=GIB, owner=ME, sandbox='box')

    def test_the_claim_becomes_the_vms_lease(self) -> None:
        self.write(CLAIM, _for_box())
        taken = claims.take_vm(
            self.top, 'vm-box.json', self.lease(), claimant=self.uid,
            uid=self.uid, alive=_alive,
        )
        self.assertEqual(taken, self.lease())
        self.assertEqual(self.names(), ['vm-box.json'])

    def test_no_claim_takes_nothing(self) -> None:
        taken = claims.take_vm(
            self.top, 'vm-box.json', self.lease(), claimant=self.uid,
            uid=self.uid, alive=_alive,
        )
        self.assertIsNone(taken)
        self.assertEqual(self.names(), [])

    def test_another_users_claim_is_named_not_removed(self) -> None:
        found = Filed(RUNNER, CLAIM)
        with mock.patch.object(claims, 'pick_vm', return_value=found):
            taken = claims.take_vm(
                self.top, 'vm-box.json', self.lease(), claimant=RUNNER,
                uid=self.uid, alive=_alive,
            )
        self.assertEqual(taken.took if taken else None,
                         Taken(uid=RUNNER, name=CLAIM))
        self.assertEqual(self.names(), ['vm-box.json'])


class TestTakenModel(unittest.TestCase):
    def test_a_name_that_is_not_a_claim_is_refused(self) -> None:
        for name in ('vm-box.json', 'claim-x.json', '../claim.json'):
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    Taken(uid=1, name=name)

    def test_a_negative_uid_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            Taken(uid=-1, name=CLAIM)


if __name__ == '__main__':
    unittest.main()
