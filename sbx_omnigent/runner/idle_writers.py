"""
Writer VMs a run keeps up only in case they are driven again.

A writer that a review or the verification gate can loop back to keeps
its session after its stage ends, so a fix turn inherits its context
(see :class:`~sbx_omnigent.runner.session_release.SessionRelease`).
While it waits, it holds a whole VM's room on the host's VM budget and
does nothing with it.

That room can be the only room there is. Two runs that each hold idle
writers, and each wait for room for their next VM, wait for each other
forever. So a run whose VM has waited long for room frees the writers
it holds idle (see :mod:`sbx_omnigent.runner.vm_room`). A writer freed
this way is driven again on a new session over the same worktree, as
after a resume. Its branch and worktree are untouched, but the new
session starts without the old one's conversation.
"""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Callable, Iterator

from sbx_omnigent.runner.context import RunContext
from sbx_omnigent.runner.session_disposal import SessionDisposal
from sbx_omnigent.runner.session_registry import SessionRegistry


class IdleWriters:
    """
    The writers a run keeps for a re-drive, and which are driven now.

    :param ctx: The run.
    :param registry: The run's sessions.
    :param disposal: Frees a session and its VM.
    :param reconcile: Commits what a writer wrote after its turn, so
        nothing it left is lost with its VM.
    """

    def __init__(
        self,
        ctx: RunContext,
        *,
        registry: SessionRegistry,
        disposal: SessionDisposal,
        reconcile: Callable[[str], None],
    ) -> None:
        self.ctx = ctx
        self._registry = registry
        self._disposal = disposal
        self._reconcile = reconcile
        self._changed = threading.Condition()
        #: Writer node ids whose session is kept for a re-drive.
        self._kept: set[str] = set()
        #: node id -> (thread, depth) for each writer being driven
        #: again or being freed. Only one thread at a time has one.
        self._busy: dict[str, tuple[int, int]] = {}

    def keep(self, node_id: str) -> None:
        """
        Note a writer whose session stays up for a re-drive.

        :param node_id: The writer's node id.
        """
        with self._changed:
            self._kept.add(node_id)

    @contextlib.contextmanager
    def driving(self, node_id: str) -> Iterator[None]:
        """
        Keep a writer from being freed while it is driven again.

        Waits while another thread frees it, so the re-drive finds its
        session either up or gone, never half freed. Re-entrant on one
        thread.

        :param node_id: The writer's node id.
        """
        me = threading.get_ident()
        with self._changed:
            self._changed.wait_for(
                lambda: self._busy.get(node_id, (me, 0))[0] == me
            )
            depth = self._busy.get(node_id, (me, 0))[1]
            self._busy[node_id] = (me, depth + 1)
        try:
            yield
        finally:
            with self._changed:
                depth = self._busy[node_id][1]
                if depth == 1:
                    del self._busy[node_id]
                else:
                    self._busy[node_id] = (me, depth - 1)
                self._changed.notify_all()

    def free(self) -> list[str]:
        """
        Free every kept writer that is not being driven now.

        :returns: The node ids whose VMs were freed.
        """
        me = threading.get_ident()
        with self._changed:
            taken = [n for n in sorted(self._kept) if n not in self._busy]
            for node_id in taken:
                self._busy[node_id] = (me, 1)
        try:
            return [n for n in taken if self._free_one(n)]
        finally:
            with self._changed:
                for node_id in taken:
                    del self._busy[node_id]
                self._changed.notify_all()

    def _free_one(self, node_id: str) -> bool:
        """
        Free one writer's VM, if it still has one up.

        A session the run already freed, or disposed with its chunk, is
        left alone. A delete that fails keeps the node's session, so a
        re-drive still finds the VM that is up.

        :param node_id: The writer's node id, held busy by the caller.
        :returns: Whether its VM was freed.
        """
        with self.ctx.lock:
            node = self.ctx.nodes.get(node_id)
            session = node.session if node is not None else None
            if (
                node is None
                or session is None
                or session in self._registry.released
                or session not in self._registry.sessions
                or session in self._registry.in_turn
            ):
                return False
        self._reconcile(node_id)
        if not self._disposal.free(
            session,
            f'{node_id}: freed its idle microVM, kept in case it was '
            f'driven again, so a VM waiting for room can start. A '
            f're-drive boots a new session on the same worktree.',
        ):
            return False
        with self.ctx.lock:
            node.session = None
        return True
