"""
Disk each run sets aside, so runs started side by side never fill it.

A run's disk is used gradually: a microVM's disk is thin-provisioned
and grows as its agent works, and a writer's worktree grows as it
builds. A run that has just started has used almost none of what it
will need, so a second run that looked only at free space would count
the first run's future use as free, and the two together could fill
the host. When that happens the guests' filesystems remount read-only
mid-run.

So each run records what it expects to need, in a reservation in the
budget's folder, and a run starting later counts every live
reservation as taken. A reservation is counted in full even after its
run has used some of it, which errs toward refusing a run, never
toward filling the host.

A reservation ends when its run releases it, or when its process
ends, so a crashed run frees what it held without anyone cleaning up
after it. Each user files its reservations in its own subfolder (see
:mod:`sbx_omnigent.vm_budget.folders`) and removes only its own; one of
another user's whose process has ended is no longer counted. Space a
run left behind (a kept worktree, a leaked guest disk) is no longer
reserved, but it is already missing from free space.
"""

from __future__ import annotations

import logging
import os
import re
import secrets
from collections.abc import Callable
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr

from sbx_omnigent.vm_budget import folders, leases, lock, owner
from sbx_omnigent.vm_budget.owner import Owner
from sbx_omnigent.vm_budget.record import BudgetError, read_regular

_logger = logging.getLogger(__name__)

#: A reservation's file name.
_FILE = re.compile(r'disk-[0-9a-f]{16}\.json')

#: A pipeline or run name: printable, so a refusal that names it never
#: carries a terminal control sequence.
_NAME = r'^[^\x00-\x1f\x7f]{1,200}$'


class Reservation(BaseModel):
    """
    The disk one run expects to use, on top of what it uses already.

    :param version: The record's format; bumped when its shape changes.
    :param size: Bytes set aside.
    :param owner: The run's process.
    :param pipeline: The run's pipeline, for messages.
    :param run: The run's id, for messages.
    """

    model_config = ConfigDict(frozen=True, extra='forbid')

    version: Literal[1] = 1
    size: StrictInt = Field(ge=0)
    owner: Owner
    pipeline: StrictStr = Field(pattern=_NAME)
    run: StrictStr = Field(pattern=_NAME)


class DiskShort(Exception):
    """
    A run does not fit beside what other runs set aside.

    :param free: Bytes free when it was measured.
    :param others: The other runs' live reservations.
    """

    def __init__(self, free: int, others: tuple[Reservation, ...]) -> None:
        super().__init__(f'{free} bytes free, {len(others)} other run(s)')
        self.free = free
        self.others = others


class DiskReservations:
    """
    The reservations of every run on the host, in the budget's folder.

    Remembers which it made, so it can release them.

    :param worktree_root: ``sbx.worktree_root``, where the server
        published the budget.
    :param alive: Whether a process still runs as a uid (injected in
        tests).
    :param me: This process (injected in tests).
    :param uid: The user whose subfolder this process files its
        reservations in (injected in tests); ``None`` for this
        process's.
    """

    def __init__(
        self,
        worktree_root: str,
        *,
        alive: Callable[[Owner, int], bool] = owner.alive,
        me: Owner | None = None,
        uid: int | None = None,
    ) -> None:
        self._root = worktree_root
        self._alive = alive
        self._me = me
        self._uid = os.geteuid() if uid is None else uid
        self._made: list[str] = []

    def reserve(
        self,
        size: int,
        *,
        pipeline: str,
        run: str,
        free: Callable[[], int] | None,
        headroom: int = 0,
    ) -> None:
        """
        Set *size* bytes aside for a run, if they fit.

        Free space is measured with the lock held, so two runs starting
        together never both count the same space.

        :param size: Bytes the run expects to use.
        :param pipeline: The run's pipeline.
        :param run: The run's id.
        :param free: Measures the bytes free, or ``None`` to record
            the reservation without checking it fits (the run was told
            to skip the check, and later runs must still count it).
        :param headroom: Bytes left for the host itself, kept once
            however many runs there are.
        :raises DiskShort: If free space, less every other live
            reservation, cannot hold *headroom* and *size*.
        :raises ValueError: If the reservation is not valid.
        :raises BudgetError: If the folder is missing or not safe, or
            a reservation in it cannot be read.
        :raises OSError: If the reservation cannot be written, or this
            process cannot be identified.
        """
        mine = Reservation(
            size=size, owner=self._owner(), pipeline=pipeline, run=run
        )
        name = f'disk-{secrets.token_hex(8)}.json'
        with lock.locked(self._root, uid=self._uid) as top:
            others = self._live(top)
            if free is not None:
                space = free()
                taken = sum(r.size for r in others)
                if space - taken < headroom + size:
                    raise DiskShort(space, tuple(others))
            leases.write(folders.own(top, self._uid), name, mine)
            self._made.append(name)

    def release(self) -> None:
        """
        Remove every reservation this object made.

        Never raises: it runs as a run ends, and a reservation left
        behind ends with its process anyway.
        """
        if not self._made:
            return
        try:
            with lock.locked(self._root, uid=self._uid) as top:
                own = folders.own(top, self._uid)
                for name in self._made:
                    leases.remove(own, name)
        except (BudgetError, OSError) as exc:
            _logger.warning('could not release disk reservations: %s', exc)
        self._made.clear()

    def _live(self, top: str) -> list[Reservation]:
        """
        Every live reservation; this user's whose process ended go.

        :param top: The budget's folder, locked.
        :returns: The live ones.
        :raises BudgetError: If a reservation cannot be read.
        """
        live, ended = folders.split(
            folders.read_every(top, read_all),
            self._uid,
            lambda filed, held: self._alive(held.owner, filed.uid),
        )
        for name in ended:
            leases.remove(folders.own(top, self._uid), name)
        return list(live.values())

    def _owner(self) -> Owner:
        """:returns: This process, as reservations name it."""
        if self._me is None:
            self._me = owner.current()
        return self._me


def read_all(
    folder: str, uid: int | None = None
) -> dict[str, Reservation]:
    """
    Every reservation in one user's subfolder.

    :param folder: The subfolder.
    :param uid: The user who must own every reservation in it, or
        ``None`` for anyone.
    :returns: Each reservation by its file name.
    :raises BudgetError: If a reservation cannot be read. It is never
        skipped: a reservation left out would let a run start the host
        has no disk for.
    """
    with os.scandir(folder) as entries:
        names = [e.name for e in entries if _FILE.fullmatch(e.name)]
    held: dict[str, Reservation] = {}
    for name in names:
        path = os.path.join(folder, name)
        try:
            text = read_regular(path, uid=uid)
            held[name] = Reservation.model_validate_json(text)
        except FileNotFoundError:
            continue  # released between the listing and the read
        except ValueError as exc:
            raise BudgetError(
                f'{path} is not a disk reservation this launcher can '
                f'read. Remove it once no run it names is running.'
            ) from exc
    return held
