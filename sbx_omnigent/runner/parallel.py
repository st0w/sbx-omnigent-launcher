"""Driving independent nodes of one stage at the same time."""

from __future__ import annotations

import concurrent.futures
import threading
from collections.abc import Callable

import click

from sbx_omnigent.runner.captures import TurnCapture

#: Runs named callables side by side and waits for all of them; see
#: :class:`ParallelNodes`.
Parallel = Callable[[str, list[tuple[str, Callable[[], None]]]], None]


class ParallelNodes:
    """
    Drive independent nodes of one stage at the same time.

    A callable, so the stages and plan approval can be handed it as a
    :data:`Parallel` and never see how it is done.

    :param interrupted: Set on Ctrl-C, so nothing new starts anywhere
        in the run.
    :param capture: Keeps the record of every turn still running when
        Ctrl-C stops them.
    """

    def __init__(
        self, *, interrupted: threading.Event, capture: TurnCapture
    ) -> None:
        self._interrupted = interrupted
        self._capture = capture

    def __call__(
        self, label: str, nodes: list[tuple[str, Callable[[], None]]]
    ) -> None:
        """
        Run every node, and wait for them all.

        Falls through to a plain call for a single node, so a pipeline
        that declares no parallelism runs exactly as it did.

        Every node starts at once. The host's VM budget decides how
        many VMs run: a node whose VM does not fit waits for room
        before it boots (see :mod:`sbx_omnigent.runner.vm_room`).

        EVERY node is awaited even after one fails. Returning early
        would leave the others driving turns in microVMs nothing is
        tracking any more — orphaned guests are the most expensive
        failure this launcher has, and a slow clean failure beats a
        fast dirty one. The first failure observed is the one raised;
        the rest are reported so a run that lost two nodes does not
        look like it lost one.

        :param label: Stage id, used to name the worker threads.
        :param nodes: ``(node_id, thunk)`` pairs to drive.
        :raises BaseException: The first failure any node raised.
        """
        if len(nodes) < 2:
            for _node_id, run in nodes:
                run()
            return
        click.echo(
            f'[parallel] {label}: driving '
            f'{", ".join(n for n, _ in nodes)} at the same time.'
        )
        failures: list[tuple[str, BaseException]] = []
        pool = concurrent.futures.ThreadPoolExecutor(
            max_workers=len(nodes),
            thread_name_prefix=f'node-{label}',
        )
        interrupted = False
        try:
            futures = {
                pool.submit(run): node_id
                for node_id, run in nodes
            }
            for future in concurrent.futures.as_completed(futures):
                try:
                    future.result()
                except BaseException as exc:
                    failures.append((futures[future], exc))
        except KeyboardInterrupt:
            # Only this thread sees Ctrl-C. Waiting for the workers here
            # meant waiting out every turn in the stage, up to the turn
            # timeout, before anything stopped. Stop now: keep what each
            # turn was doing, start nothing new, and leave the VMs to
            # teardown, which runs as this propagates.
            interrupted = True
            self._interrupted.set()
            click.echo(
                f'[interrupt] {label}: stopping now, without waiting for '
                f'the turns still running.',
                err=True,
            )
            self._capture.interrupted()
            raise
        finally:
            pool.shutdown(wait=not interrupted, cancel_futures=interrupted)
        if not failures:
            return
        for node_id, error in failures[1:]:
            click.echo(f'[parallel] {label}: {node_id} also failed: {error}')
        raise failures[0][1]
