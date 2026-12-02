"""A run frees the writer VMs it keeps idle when room runs short.

Run: python -m unittest tests.test_runner_idle_writers
"""

from __future__ import annotations

import threading
import unittest
from unittest import mock

from sbx_omnigent.runner.context import RunContext
from sbx_omnigent.runner.idle_writers import IdleWriters
from sbx_omnigent.runner.records.results import NodeResult
from sbx_omnigent.runner.session_registry import SessionRegistry


class _IdleTest(unittest.TestCase):
    """A run whose ``build`` writer is kept up with session ``s1``."""

    def setUp(self) -> None:
        self.nodes: dict[str, NodeResult] = {}
        self.ctx = RunContext(
            config=mock.Mock(), worktrees=mock.Mock(),
            sessions=mock.Mock(), run_id='r1', nodes=self.nodes,
            stage_by_id={}, lock=threading.RLock(), max_rounds=2,
        )
        self.registry = SessionRegistry()
        #: What happened, in order: late work landed, VMs freed.
        self.events: list[tuple[str, str]] = []
        self.disposal = mock.Mock()
        self.disposal.free.side_effect = self.dispose
        self.disposes = True
        self.idle = IdleWriters(
            self.ctx, registry=self.registry, disposal=self.disposal,
            reconcile=lambda node: self.events.append(('land', node)),
        )
        self.writer('build', 's1')
        self.idle.keep('build')

    def dispose(self, session: str, why: str) -> bool:
        self.events.append(('free', session))
        return self.disposes

    def writer(self, node_id: str, session: str | None) -> None:
        self.nodes[node_id] = NodeResult(
            node_id, 'writer', worktree=f'/wt/{node_id}', session=session
        )
        if session is not None:
            self.registry.sessions.append(session)


class TestFree(_IdleTest):
    def test_a_kept_writer_is_freed(self) -> None:
        self.assertEqual(self.idle.free(), ['build'])
        self.assertIsNone(self.nodes['build'].session)

    def test_its_late_work_lands_before_the_vm_goes(self) -> None:
        self.idle.free()
        self.assertEqual(self.events, [('land', 'build'), ('free', 's1')])

    def test_a_writer_never_kept_is_left_alone(self) -> None:
        self.writer('other', 's2')
        self.idle.free()
        self.assertEqual(self.nodes['other'].session, 's2')

    def test_one_driven_again_is_left_alone(self) -> None:
        with self.idle.driving('build'):
            self.assertEqual(self.idle.free(), [])
        self.assertEqual(self.nodes['build'].session, 's1')

    def test_a_failed_delete_keeps_its_session(self) -> None:
        self.disposes = False
        self.assertEqual(self.idle.free(), [])
        self.assertEqual(self.nodes['build'].session, 's1')

    def test_a_session_already_gone_is_not_freed_again(self) -> None:
        for gone in ('released', 'disposed with its chunk', 'none'):
            with self.subTest(gone=gone):
                self.events.clear()
                self.registry.released.clear()
                self.registry.sessions.clear()
                self.writer('build', 's1')
                if gone == 'released':
                    self.registry.released.add('s1')
                elif gone == 'disposed with its chunk':
                    self.registry.sessions.clear()
                else:
                    self.nodes['build'].session = None
                self.assertEqual(self.idle.free(), [])
                self.assertEqual(self.events, [])

    def test_one_given_a_new_session_can_be_freed_again(self) -> None:
        self.idle.free()
        self.writer('build', 's2')  # a re-drive booted a new one
        self.assertEqual(self.idle.free(), ['build'])


class TestDriving(_IdleTest):
    def test_it_is_re_entrant_on_one_thread(self) -> None:
        with self.idle.driving('build'), self.idle.driving('build'):
            pass
        self.assertEqual(self.idle.free(), ['build'])

    def test_a_re_drive_waits_while_the_writer_is_freed(self) -> None:
        freeing, release = threading.Event(), threading.Event()

        def slow(session: str, why: str) -> bool:
            freeing.set()
            release.wait(5)
            return True

        self.disposal.free.side_effect = slow
        seen: list[str | None] = []

        def redrive() -> None:
            with self.idle.driving('build'):
                seen.append(self.nodes['build'].session)

        freer = threading.Thread(target=self.idle.free)
        freer.start()
        self.assertTrue(freeing.wait(5))
        driver = threading.Thread(target=redrive)
        driver.start()
        driver.join(0.2)
        self.assertTrue(driver.is_alive(), 'the re-drive did not wait')
        release.set()
        freer.join(5)
        driver.join(5)
        self.assertEqual(seen, [None])


if __name__ == '__main__':
    unittest.main()
