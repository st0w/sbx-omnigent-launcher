"""Driving independent nodes of one stage at the same time.

Run: python -m unittest tests.test_runner_parallel
"""

from __future__ import annotations

import concurrent.futures
import threading
import time
import unittest
from unittest import mock

import click

from sbx_omnigent.runner.parallel import ParallelNodes


class _ParallelTest(unittest.TestCase):
    def setUp(self) -> None:
        echo = mock.patch.object(click, 'echo')
        self.echo = echo.start()
        self.addCleanup(echo.stop)
        self.interrupted = threading.Event()
        self.capture = mock.Mock()
        self.parallel = ParallelNodes(
            interrupted=self.interrupted, capture=self.capture,
        )


class TestRunningNodes(_ParallelTest):
    def test_every_node_runs(self) -> None:
        ran: list[str] = []
        self.parallel('review', [
            ('a', lambda: ran.append('a')), ('b', lambda: ran.append('b')),
        ])
        self.assertEqual(sorted(ran), ['a', 'b'])

    def test_one_node_runs_on_this_thread(self) -> None:
        # A pipeline that declares no parallelism runs as it always did.
        threads: list[threading.Thread] = []

        def record() -> None:
            threads.append(threading.current_thread())

        self.parallel('review', [('a', record)])
        self.assertEqual(threads, [threading.current_thread()])

    def test_nodes_run_at_the_same_time(self) -> None:
        both = threading.Barrier(2, timeout=5)
        self.parallel('review', [('a', both.wait), ('b', both.wait)])

    def test_more_than_four_nodes_run_at_the_same_time(self) -> None:
        # The VM budget decides how many VMs fit, not a count of nodes.
        every = threading.Barrier(6, timeout=5)
        self.parallel('review', [(n, every.wait) for n in 'abcdef'])


class TestAFailedNode(_ParallelTest):
    def test_every_other_node_is_still_awaited(self) -> None:
        # Returning early would leave the others driving turns in VMs
        # nothing tracks any more.
        finished = threading.Event()

        def fails() -> None:
            raise RuntimeError('a failed')

        def slow() -> None:
            time.sleep(0.2)
            finished.set()

        with self.assertRaises(RuntimeError):
            self.parallel('review', [('a', fails), ('b', slow)])
        self.assertTrue(finished.is_set())

    def test_the_rest_are_reported(self) -> None:
        def fails(name: str):
            def run() -> None:
                raise RuntimeError(f'{name} failed')
            return run

        with self.assertRaises(RuntimeError):
            self.parallel('review', [('a', fails('a')), ('b', fails('b'))])
        said = ' '.join(str(c.args[0]) for c in self.echo.call_args_list)
        self.assertIn('also failed', said)


class TestCtrlC(_ParallelTest):
    """
    Ctrl-C means stop, not "stop once every parallel turn is done".

    Live (k8s-clusters-1, k2): Ctrl-C during four parallel reviews left
    the runner waiting for all four to finish their turns, up to the
    two-hour turn timeout, before it tore anything down. Only the main
    thread sees the interrupt; the executor then joined its workers.
    """

    def interrupt(self) -> float:
        """Ctrl-C while two nodes are busy; how long stopping took."""
        release = threading.Event()
        self.addCleanup(release.set)

        def busy() -> None:
            release.wait(10)

        def interrupted(*_a: object, **_k: object) -> None:
            raise KeyboardInterrupt

        started = time.monotonic()
        with mock.patch.object(
            concurrent.futures, 'as_completed', side_effect=interrupted
        ), self.assertRaises(KeyboardInterrupt):
            self.parallel('review', [('a', busy), ('b', busy)])
        return time.monotonic() - started

    def test_it_stops_without_waiting(self) -> None:
        self.assertLess(self.interrupt(), 2.0)

    def test_nothing_new_starts_anywhere(self) -> None:
        self.interrupt()
        self.assertTrue(self.interrupted.is_set())

    def test_the_turns_in_flight_are_captured(self) -> None:
        self.interrupt()
        self.capture.interrupted.assert_called_once_with()


if __name__ == '__main__':
    unittest.main()
