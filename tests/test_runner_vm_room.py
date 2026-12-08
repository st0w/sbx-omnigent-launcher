"""A run sets room aside on the host's VM budget for each of its VMs.

Run: python -m unittest tests.test_runner_vm_room
"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from sbx_omnigent.pipeline.load import load_pipeline
from sbx_omnigent.runner import vm_room
from sbx_omnigent.runner.errors import PipelineRunError, RunInterrupted
from sbx_omnigent.runner.records.results import NodeResult
from sbx_omnigent.runner.run import PipelineRunner
from sbx_omnigent.swarm_session import SwarmSessionError
from sbx_omnigent.vm_budget import folders, leases, record
from sbx_omnigent.vm_budget.leases import Lease
from sbx_omnigent.vm_budget.ledger import Ledger
from sbx_omnigent.vm_budget.owner import Owner
from sbx_omnigent.vm_budget.record import Budget
from sbx_omnigent.vm_budget.sizes import GIB
from tests.support.vm_host import mine

_PIPELINE = """\
name: app
repo: ./proj
publish: local
task: |
  add parse_ports
agents:
  build: {template: coder}
stages:
  - {id: build, run: build, write: true}
"""

W = '/wt/runs/app/r1/nodes/build'


class _Budgeted(unittest.TestCase):
    """Room for two session VMs, and a ledger over it."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        record.publish(
            str(self.root), Budget(budget=8 * GIB, session_vm=4 * GIB)
        )
        self.top = os.path.join(str(self.root), record.FOLDER)
        self.folder = folders.own(self.top, os.geteuid())
        self.said: list[str] = []
        self.ledger = Ledger(
            str(self.root), listed=mine, say=self.said.append,
            sleep=lambda _s: None,
        )

    def held(self) -> dict[str, Lease]:
        return leases.read_all(self.folder)

    def claims(self) -> list[Lease]:
        return [lease for lease in self.held().values()
                if lease.sandbox is None]


class TestClaimed(_Budgeted):
    def test_no_budget_claims_nothing(self) -> None:
        with vm_room.claimed(None, W, 'build'):
            pass

    def test_the_claim_stays_for_the_vm_to_take(self) -> None:
        with vm_room.claimed(self.ledger, W, 'build'):
            pass
        (claim,) = self.claims()
        self.assertEqual(claim.worktree, W)
        self.assertEqual(claim.memory, 4 * GIB)

    def test_a_failed_ask_gives_the_claim_back(self) -> None:
        with self.assertRaises(SwarmSessionError):
            with vm_room.claimed(self.ledger, W, 'build'):
                raise SwarmSessionError('refused')
        self.assertEqual(self.claims(), [])

    def test_a_budget_it_cannot_read_fails_the_node(self) -> None:
        os.unlink(os.path.join(self.top, record.RECORD))
        with self.assertRaises(PipelineRunError) as caught:
            with vm_room.claimed(self.ledger, W, 'build'):
                self.fail('claimed')
        self.assertIn('build: no room can be set aside', str(caught.exception))


class TestGiveBack(_Budgeted):
    def test_nothing_to_give_back_is_fine(self) -> None:
        vm_room.give_back(None, W)
        vm_room.give_back(self.ledger, None)
        vm_room.give_back(self.ledger, W)

    def test_a_claim_no_vm_took_is_given_back(self) -> None:
        self.ledger.claim(W)
        vm_room.give_back(self.ledger, W)
        self.assertEqual(self.claims(), [])

    def test_a_folder_it_cannot_use_only_says_so(self) -> None:
        os.chmod(self.folder, 0o770)
        self.addCleanup(os.chmod, self.folder, 0o750)
        with mock.patch('click.echo') as echo:
            vm_room.give_back(self.ledger, W)
        self.assertIn('could not give back', echo.call_args.args[0])


class TestHeld(_Budgeted):
    def test_no_budget_holds_nothing(self) -> None:
        with vm_room.held(None, 'gate', '8g'):
            pass

    def test_a_vm_is_leased_while_it_is_up(self) -> None:
        with vm_room.held(self.ledger, 'gate', '2g'):
            inside = self.held()['vm-gate.json']
        self.assertEqual(inside.memory, 2 * GIB)
        self.assertTrue(self.held()['vm-gate.json'].created)


class TestALongWait(_Budgeted):
    """A VM that waits long for room frees the run's idle writers."""

    def setUp(self) -> None:
        super().setUp()
        self.now = 0.0
        self.listed = {'a', 'b'}
        for name in self.listed:  # Both rooms, held by another run.
            leases.write(self.folder, leases.vm_file(name), Lease(
                memory=4 * GIB, owner=Owner(pid=1, start=1),
                sandbox=name, created=True,
            ))
        self.ledger = Ledger(
            str(self.root), listed=lambda: mine(*self.listed),
            say=self.said.append, sleep=self.sleep, clock=lambda: self.now,
        )
        self.freed_at: list[float] = []
        self.frees_on = 2
        self.ends_at: float | None = None
        echo = mock.patch('click.echo')
        self.echo = echo.start()
        self.addCleanup(echo.stop)

    def sleep(self, seconds: float) -> None:
        self.now += seconds
        if self.ends_at is not None and self.now >= self.ends_at:
            self.listed.discard('a')  # another run's VM ends

    def free_idle(self) -> list[str]:
        self.freed_at.append(self.now)
        if len(self.freed_at) < self.frees_on:
            return []
        self.listed.discard('a')
        return ['impl-a']

    def test_nothing_is_freed_before_it_has_waited_long(self) -> None:
        self.ends_at = vm_room.STALL_S - 5
        with vm_room.claimed(self.ledger, W, 'build', self.free_idle):
            pass
        self.assertEqual(self.freed_at, [])

    def test_idle_writers_are_freed_each_time_it_waits_that_long(
        self,
    ) -> None:
        with vm_room.claimed(self.ledger, W, 'build', self.free_idle):
            pass
        self.assertEqual(
            self.freed_at, [vm_room.STALL_S, 2 * vm_room.STALL_S]
        )
        self.assertEqual(len(self.claims()), 1)
        self.assertIn(
            'build has waited 1200s for room, so this run freed the '
            'idle VMs of impl-a.', self.echo.call_args.args[0],
        )

    def test_a_sandbox_the_run_makes_frees_them_too(self) -> None:
        self.frees_on = 1
        with vm_room.held(self.ledger, 'gate', '4g', self.free_idle):
            pass
        self.assertEqual(self.freed_at, [vm_room.STALL_S])

    def test_without_a_way_to_free_them_it_only_waits(self) -> None:
        self.ends_at = 3 * vm_room.STALL_S
        with vm_room.claimed(self.ledger, W, 'build'):
            pass
        self.assertEqual(self.freed_at, [])
        self.assertEqual(len(self.claims()), 1)


class TestTheRunnersSessions(_Budgeted):
    """Every session the runner asks for has room set aside first."""

    def runner(self) -> PipelineRunner:
        (self.root / 'pipeline.yaml').write_text(_PIPELINE, encoding='utf-8')
        config = load_pipeline(self.root / 'pipeline.yaml')
        self.sc = mock.Mock(name='sessions')
        self.sc.create.return_value = 'sid-1'
        return PipelineRunner(
            config, session_client=self.sc,
            worktree_manager=mock.Mock(name='worktrees'), run_id='r1',
            agent_ids={'build': 'ag-build'}, swap_age_s=lambda: 0.0,
            vm_budget=self.ledger,
        )

    def test_room_is_claimed_before_the_session_is_asked_for(self) -> None:
        runner = self.runner()
        seen: list[int] = []
        self.sc.create.side_effect = (
            lambda **_kw: seen.append(len(self.claims())) or 'sid-1'
        )
        runner._driver.create('build', W, 'rw', 'build')
        self.assertEqual(seen, [1])

    def test_a_refused_session_gives_its_claim_back(self) -> None:
        runner = self.runner()
        self.sc.create.side_effect = SwarmSessionError('refused')
        with self.assertRaises(SwarmSessionError):
            runner._driver.create('build', W, 'rw', 'build')
        self.assertEqual(self.claims(), [])

    def test_an_interrupt_while_waiting_gives_the_claim_back(self) -> None:
        runner = self.runner()
        claim = self.ledger.claim

        def claim_then_interrupt(worktree: str, **_kw: object) -> None:
            claim(worktree)
            runner._interrupted.set()  # Ctrl-C while it waited

        with mock.patch.object(
            self.ledger, 'claim', side_effect=claim_then_interrupt
        ):
            with self.assertRaises(RunInterrupted):
                runner._driver.create('build', W, 'rw', 'build')
        self.sc.create.assert_not_called()
        self.assertEqual(self.claims(), [])

    def test_freeing_a_session_gives_back_a_claim_left_over(self) -> None:
        runner = self.runner()
        session = runner._driver.create('build', W, 'rw', 'build')
        # The launch never took the claim: no VM was created for it.
        self.assertTrue(runner._disposal.free(session, 'done'))
        self.assertEqual(self.claims(), [])

    def test_disposing_sessions_gives_back_claims_left_over(self) -> None:
        runner = self.runner()
        session = runner._driver.create('build', W, 'rw', 'build')
        runner._disposal.dispose([session])
        self.assertEqual(self.claims(), [])

    def test_a_long_wait_frees_the_writers_the_run_keeps_idle(self) -> None:
        runner = self.runner()
        session = runner._driver.create('build', W, 'rw', 'build')
        runner._nodes['build'] = NodeResult(
            'build', 'writer', worktree=W, session=session
        )
        runner._idle.keep('build')
        assert runner._ctx.free_idle_vms is not None
        with mock.patch.object(runner._writer, 'reconcile_late_writes'):
            self.assertEqual(runner._ctx.free_idle_vms(), ['build'])
        self.sc.dispose.assert_called_once_with('sid-1')

    def test_a_session_that_would_not_dispose_keeps_its_claim(self) -> None:
        runner = self.runner()
        session = runner._driver.create('build', W, 'rw', 'build')
        self.sc.dispose.side_effect = SwarmSessionError('busy')
        runner._disposal.dispose([session])
        self.assertEqual(len(self.claims()), 1)


if __name__ == '__main__':
    unittest.main()
