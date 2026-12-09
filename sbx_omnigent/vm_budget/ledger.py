"""
Admitting VMs against the budget, across every process on the host.

Every admission reads the leases under the budget's one lock (see
:mod:`sbx_omnigent.vm_budget.lock`), so two processes, or two threads
of the server, never both take the last room. The lock is held only to
read and write leases, never while a VM is created, and never while a
VM waits for room.

A runner waits for room before it asks the server for a session, and
leaves a claim (see :mod:`sbx_omnigent.vm_budget.leases`). The server's
launcher then turns that claim into its VM's lease without waiting. It
must not wait long: Omnigent fails a message waiting on a launch after
its rendezvous budget (``MANAGED_LAUNCH_RENDEZVOUS_TIMEOUT_S``, 240 s
by default), and the runner would launch the session again while the
first launch still waited. A session nobody claimed for waits a short
while and then fails.

What has ended is pruned only when room runs short (see
:mod:`sbx_omnigent.vm_budget.counting`). Each user files its leases in
its own subfolder (see :mod:`sbx_omnigent.vm_budget.folders`). A
claim the server takes over from a runner of another user is named in
the VM's lease rather than removed (see
:mod:`sbx_omnigent.vm_budget.claims`).
"""

from __future__ import annotations

import contextlib
import logging
import os
import time
from collections.abc import Callable, Iterator

from sbx_omnigent.vm_budget import (
    claims,
    counting,
    folders,
    leases,
    lock,
    owner,
    record,
    sizes,
)
from sbx_omnigent.vm_budget.leases import Lease
from sbx_omnigent.vm_budget.listing import Listing, local_listing
from sbx_omnigent.vm_budget.owner import Owner
from sbx_omnigent.vm_budget.record import Budget, BudgetError

_logger = logging.getLogger(__name__)

#: How often a waiting VM checks for room again.
_POLL_S = 5.0

#: How often a waiting VM says it is still waiting.
_NOTE_EVERY_S = 300.0


class BudgetFull(BudgetError):
    """A VM waited as long as it may, and the budget had no room."""


class Ledger:
    """
    The host's VM leases, in ``sbx.worktree_root``.

    :param worktree_root: ``sbx.worktree_root``, where the server
        published the budget.
    :param listed: The sandboxes sbx lists, and whose they are: this
        user's sbx by default, or the sbx service's.
    :param alive: Whether a process still runs as a uid (injected in
        tests).
    :param me: This process (injected in tests).
    :param sleep: Waits between checks (injected in tests).
    :param clock: Monotonic seconds (injected in tests).
    :param say: Where waiting is reported.
    :param uid: The user whose subfolder this process files its leases
        in (injected in tests); ``None`` for this process's.
    """

    def __init__(
        self,
        worktree_root: str,
        *,
        listed: Callable[[], Listing] = local_listing,
        alive: Callable[[Owner, int], bool] = owner.alive,
        me: Owner | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        say: Callable[[str], None] = _logger.warning,
        uid: int | None = None,
    ) -> None:
        self._root = worktree_root
        self._listed = listed
        self._alive = alive
        self._me = me
        self._sleep = sleep
        self._clock = clock
        self._say = say
        self._uid = os.geteuid() if uid is None else uid

    def budget(self) -> Budget:
        """
        The budget the server published.

        :returns: It.
        :raises BudgetError: If there is none, or it cannot be read.
        """
        return record.read(self._root, uid=self._uid)

    def claim(
        self,
        worktree: str,
        *,
        waiting: Callable[[float], None] | None = None,
    ) -> None:
        """
        Set room aside for a session the runner is about to ask for.

        Waits as long as it takes: a runner has nothing else to do
        until its VM can start.

        :param worktree: The worktree the session mounts.
        :param waiting: Told how long it has waited, after each check
            that found no room.
        :raises BudgetError: If one session VM is more than the whole
            budget, or the budget cannot be read.
        """
        memory = self.budget().session_vm
        lease = Lease(memory=memory, owner=self._owner(), worktree=worktree)
        self._admit(
            leases.claim_file(), lease, f'a VM for {worktree}', None,
            waiting,
        )

    def release_claim(self, worktree: str) -> bool:
        """
        Give back a claim of this process that no VM took.

        :param worktree: The worktree it was for.
        :returns: Whether there was one to give back.
        """
        me = self._owner()
        with lock.locked(self._root, uid=self._uid) as top:
            return claims.give_back(
                top, uid=self._uid, worktree=worktree, me=me
            )

    @contextlib.contextmanager
    def admitted(
        self,
        sandbox: str,
        *,
        memory: int | None = None,
        worktree: str | None = None,
        wait_s: float | None = None,
    ) -> Iterator[None]:
        """
        Hold a lease for a VM while it is created.

        Its lease is written before ``sbx create``, marked created when
        the block finishes, and removed when the block fails.

        :param sandbox: The sandbox name.
        :param memory: Bytes it is created with; ``None`` for a
            session VM's.
        :param worktree: The worktree its session mounts. A claim for
            it is taken over, with no wait.
        :param wait_s: Longest wait for room, or ``None`` for no limit.
        :raises BudgetFull: If the wait ran out.
        :raises BudgetError: If it can never fit, or the budget cannot
            be read.
        """
        name = leases.vm_file(sandbox)
        lease = Lease(
            memory=self.budget().session_vm if memory is None else memory,
            owner=self._owner(),
            sandbox=sandbox,
            worktree=worktree,
        )
        taken = None if worktree is None else self._take_claim(name, lease)
        if taken is None:
            self._admit(name, lease, f'sandbox {sandbox}', wait_s)
        else:
            lease = taken  # it may name the claim it took
        try:
            yield
        except BaseException:
            self._settle(name, None)
            raise
        self._settle(name, lease.model_copy(update={'created': True}))

    @contextlib.contextmanager
    def held(
        self,
        sandbox: str,
        *,
        memory: str | None,
        waiting: Callable[[float], None] | None = None,
    ) -> Iterator[None]:
        """
        Hold a lease for a VM this process creates and removes itself.

        Waits as long as it takes for room. When the block ends, however
        it ends, the lease is left to sbx's listing: it ends once sbx no
        longer lists the VM. A VM the block failed to remove so stays
        charged for as long as it is up.

        :param sandbox: The sandbox name.
        :param memory: Its ``--memory`` value, or ``None`` when it is
            created without one (charged sbx's default).
        :param waiting: Told how long it has waited, after each check
            that found no room.
        :raises BudgetError: If it can never fit, its size cannot be
            read, or the budget cannot be read.
        """
        name = leases.vm_file(sandbox)
        lease = Lease(
            memory=_charge(sandbox, memory),
            owner=self._owner(),
            sandbox=sandbox,
        )
        self._admit(name, lease, f'sandbox {sandbox}', None, waiting)
        try:
            yield
        finally:
            self._settle(name, lease.model_copy(update={'created': True}))

    @contextlib.contextmanager
    def claim_vm(
        self,
        sandbox: str,
        *,
        memory: str | None,
        waiting: Callable[[float], None] | None = None,
    ) -> Iterator[None]:
        """
        Set room aside for a VM the sbx service makes for this process.

        Waits as long as it takes for room. The service's VM takes the
        claim over (see :meth:`made_for`); when the block ends the
        claim is removed, and a VM still up stays charged to the
        service's lease.

        :param sandbox: The sandbox name the service will make.
        :param memory: Its ``--memory`` value, or ``None`` when it is
            created without one (charged sbx's default).
        :param waiting: Told how long it has waited, after each check
            that found no room.
        :raises BudgetError: If it can never fit, its size cannot be
            read, or the budget cannot be read.
        """
        name = leases.claim_file()
        lease = Lease(
            memory=_charge(sandbox, memory), owner=self._owner(), vm=sandbox
        )
        self._admit(name, lease, f'sandbox {sandbox}', None, waiting)
        try:
            yield
        finally:
            self._settle(name, None)

    @contextlib.contextmanager
    def made_for(
        self, claimant: int, sandbox: str, *, memory: str | None
    ) -> Iterator[None]:
        """
        Charge a VM made for *claimant* to the room it set aside.

        For the sbx service, which makes VMs for runners of other
        users. It never waits: a runner that set no room aside, or too
        little, is refused, so no runner gets a VM past the budget.
        When the block ends the lease is left to sbx's listing, as with
        :meth:`held`.

        :param claimant: The user the VM is made for.
        :param sandbox: The sandbox name.
        :param memory: Its ``--memory`` value, or ``None`` when it is
            created without one (charged sbx's default).
        :raises BudgetError: If *claimant* set no room aside for it, its
            size cannot be read, or the budget cannot be read.
        """
        name = leases.vm_file(sandbox)
        lease = Lease(
            memory=_charge(sandbox, memory),
            owner=self._owner(),
            sandbox=sandbox,
        )
        with lock.locked(self._root, uid=self._uid) as top:
            taken = claims.take_vm(
                top, name, lease, claimant=claimant, uid=self._uid,
                alive=self._alive,
            )
        if taken is None:
            raise BudgetError(
                f'no room was set aside for sandbox {sandbox}: its runner '
                f'must claim room for it first'
            )
        try:
            yield
        finally:
            self._settle(name, taken.model_copy(update={'created': True}))

    def _take_claim(self, name: str, lease: Lease) -> Lease | None:
        """
        Turn a live claim for *lease*'s worktree into *lease*.

        :param name: The VM lease's file name.
        :param lease: The VM's lease.
        :returns: The lease written, or ``None`` when no claim was
            taken.
        """
        with lock.locked(self._root, uid=self._uid) as top:
            return claims.take(
                top, name, lease, uid=self._uid, alive=self._alive
            )

    def _admit(
        self,
        name: str,
        lease: Lease,
        what: str,
        wait_s: float | None,
        waiting: Callable[[float], None] | None = None,
    ) -> None:
        """
        Write *lease* once there is room for it.

        *waiting* is called with the lock released, so it may free
        room through this ledger.

        :param name: Its file name.
        :param lease: The lease.
        :param what: The VM, for messages.
        :param wait_s: Longest wait, or ``None`` for no limit.
        :param waiting: Told how long it has waited, after each check
            that found no room.
        :raises BudgetFull: If the wait ran out.
        :raises BudgetError: If it can never fit.
        """
        start = self._clock()
        noted: float | None = None
        while True:
            budget = self.budget()
            if lease.memory > budget.budget:
                raise BudgetError(
                    f'{what} needs {sizes.gib(lease.memory)}, more than '
                    f'the whole VM budget of {sizes.gib(budget.budget)}'
                )
            with lock.locked(self._root, uid=self._uid) as top:
                held = counting.held_beside(
                    top,
                    uid=self._uid,
                    need=lease.memory,
                    budget=budget.budget,
                    listed=self._listed,
                    alive=self._alive,
                )
                if held is None:
                    leases.write(folders.own(top, self._uid), name, lease)
                    if noted is not None:
                        self._say(
                            f'[budget] {what} admitted after '
                            f'{self._clock() - start:.0f}s'
                        )
                    return
            now = self._clock()
            if wait_s is not None and now - start >= wait_s:
                raise BudgetFull(
                    f'no room for {what} after {wait_s:.0f}s: it needs '
                    f'{sizes.gib(lease.memory)}, and VMs hold '
                    f'{sizes.gib(held[0])} of {sizes.gib(budget.budget)}'
                )
            if noted is None or now - noted >= _NOTE_EVERY_S:
                noted = now
                self._say(
                    f'[budget] {what} waits for memory: it needs '
                    f'{sizes.gib(lease.memory)}, and {held[1]} VM(s) hold '
                    f'{sizes.gib(held[0])} of {sizes.gib(budget.budget)}'
                )
            if waiting is not None:
                waiting(now - start)
            self._sleep(_POLL_S)

    def _settle(self, name: str, lease: Lease | None) -> None:
        """
        Replace or remove a VM's lease once its create has finished.

        Never raises: the VM's fate is already decided, and failing it
        here would leak a VM that exists. A lease left unsettled only
        overcharges, until its process ends.

        :param name: Its file name.
        :param lease: Its new lease, or ``None`` to remove it.
        """
        try:
            with self._locked() as mine:
                if lease is None:
                    leases.remove(mine, name)
                else:
                    leases.write(mine, name, lease)
        except (BudgetError, OSError) as exc:
            _logger.warning('could not settle VM lease %s: %s', name, exc)

    @contextlib.contextmanager
    def _locked(self) -> Iterator[str]:
        """
        Hold the budget's lock.

        :returns: This user's subfolder.
        :raises BudgetError: If the folder or the subfolder is not
            safe.
        """
        with lock.locked(self._root, uid=self._uid) as top:
            yield folders.own(top, self._uid)

    def _owner(self) -> Owner:
        """:returns: This process, as leases name it."""
        if self._me is None:
            self._me = owner.current()
        return self._me


def _charge(sandbox: str, memory: str | None) -> int:
    """
    What a VM created with *memory* is charged.

    :param sandbox: The sandbox, for the message.
    :param memory: Its ``--memory`` value, or ``None`` for sbx's
        default.
    :returns: Bytes.
    :raises BudgetError: If the size cannot be read.
    """
    try:
        return sizes.charge(memory, sizes.host_memory())
    except (OSError, ValueError) as exc:
        raise BudgetError(f'cannot size sandbox {sandbox}: {exc}') from exc
