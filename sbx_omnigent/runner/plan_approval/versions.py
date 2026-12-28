"""The versions of a plan, as it moves through approval.

Each round of approval used to drive the planner to write the whole
plan again, from its memory of the conversation, and keep the result as
the plan of record. Nothing compared it with the plan before it, the
human never saw it, and the checker read it with no idea what had
changed. Live, on 2026-11-30, a 48,237-character plan the human had
approved as written was regenerated before its first check, and three
more rounds each regenerated it again; the planner itself lost track of
which version a checker had read.

So every plan the gate accepts is kept here as a numbered version, and
every change between two versions is a diff the human and the checker
can read.
"""

from __future__ import annotations

import difflib
from collections.abc import Sequence

from pydantic import StrictInt

from sbx_omnigent.runner.records.saved import SavedModel

#: Lines of context around each change in a diff.
_CONTEXT = 2


class PlanVersion(SavedModel):
    """
    One version of a plan.

    :param number: 1 for the first, counting up.
    :param text: The plan, exactly as accepted.
    :param source: ``'approved'`` for text the human approved as it
        stands, ``'rewritten'`` for a rewrite the human approved after
        reading it.

    Read back from run state, a version that is not a whole record is
    dropped.
    """

    number: StrictInt
    text: str
    source: str


def plan_diff(old: PlanVersion, new: PlanVersion) -> str:
    """
    What changed between two versions, as a unified diff.

    :param old: The earlier version.
    :param new: The later version.
    :returns: The diff, or ``''`` when the two are the same.
    """
    return '\n'.join(
        difflib.unified_diff(
            old.text.splitlines(), new.text.splitlines(),
            fromfile=f'plan version {old.number}',
            tofile=f'plan version {new.number}',
            n=_CONTEXT, lineterm='',
        )
    )


def diff_size(diff: str) -> tuple[int, int]:
    """
    How many lines a diff adds and removes.

    :param diff: A unified diff from :func:`plan_diff`.
    :returns: ``(added, removed)``.
    """
    added = removed = 0
    for line in diff.splitlines():
        if line.startswith(('+++', '---')):
            continue
        if line.startswith('+'):
            added += 1
        elif line.startswith('-'):
            removed += 1
    return added, removed


def same_text(a: str | None, b: str | None) -> bool:
    """
    Whether two texts are the same plan, ignoring outer whitespace.

    :param a: A text, or ``None``.
    :param b: Another, or ``None``.
    :returns: ``True`` when both have content and it is equal.
    """
    return bool(a and b and a.strip() and a.strip() == b.strip())


class PlanVersions:
    """The versions of one plan, and which one was checked last."""

    def __init__(self) -> None:
        self._versions: list[PlanVersion] = []
        self._checked: PlanVersion | None = None

    @classmethod
    def resumed(
        cls, versions: Sequence[PlanVersion], settled: PlanVersion
    ) -> PlanVersions:
        """
        The versions an earlier attempt kept, for a resume to number on.

        :param versions: The versions, oldest first, as the run state
            kept them.
        :param settled: The version that was final, which its checks
            read last.
        :returns: The versions, with *settled* as the one checked last.
        """
        resumed = cls()
        resumed._versions = list(versions)
        resumed._checked = settled
        return resumed

    def all(self) -> tuple[PlanVersion, ...]:
        """:returns: Every version, oldest first."""
        return tuple(self._versions)

    @property
    def latest(self) -> PlanVersion | None:
        """The newest version, or ``None`` before the first."""
        return self._versions[-1] if self._versions else None

    def add(self, text: str, source: str) -> PlanVersion:
        """
        Keep *text* as the next version, unless it is the newest one.

        :param text: The plan.
        :param source: How it came to be: see :class:`PlanVersion`.
        :returns: The new version, or the newest one when *text* is
            the same plan.
        """
        latest = self.latest
        if latest is not None and same_text(latest.text, text):
            return latest
        version = PlanVersion(
            number=len(self._versions) + 1, text=text, source=source
        )
        self._versions.append(version)
        return version

    def changes(self, version: PlanVersion) -> str:
        """
        The diff from the version before *version*.

        :param version: A version kept here.
        :returns: The diff, or ``''`` for the first version.
        """
        if version.number < 2:
            return ''
        return plan_diff(self._versions[version.number - 2], version)

    def checked(self, version: PlanVersion) -> None:
        """
        Note that *version* has been checked.

        :param version: The version the checks read.
        """
        self._checked = version

    def check_note(self, version: PlanVersion) -> str:
        """
        What a checker is told about the version it checks.

        It still reads the whole plan, since a change can contradict a
        passage it did not touch. The diff tells it which text is new
        since the last check, which it had no way to know.

        :param version: The version about to be checked.
        :returns: The note, starting with a blank line.
        """
        size = f'{len(version.text):,} characters'
        last = self._checked
        if last is None:
            return (
                f'\n\nThis is version {version.number} of the plan '
                f'({size}), and the first check of it.'
            )
        if last.number == version.number:
            return (
                f'\n\nThis is version {version.number} of the plan '
                f'({size}). It was checked before, and the human approved '
                f'it again unchanged after settling what that check found.'
            )
        diff = plan_diff(last, version)
        return (
            f'\n\nThis is version {version.number} of the plan ({size}). '
            f'Version {last.number} was checked before, and the human '
            f'settled what that check found. Read the whole plan as '
            f'before, since a change can contradict text it did not '
            f'touch, and check every changed passage.'
            f'\n\n--- What changed since version {last.number} ---\n'
            f'{diff}\n--- End of the changes ---'
        )
