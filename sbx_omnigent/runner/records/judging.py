"""A judge's choice between competing implementations."""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import Annotated, ClassVar

from pydantic import StrictBool, StrictInt

from sbx_omnigent.record_paths import RETAINED_DIR
from sbx_omnigent.runner.records.saved import KEPT, Pairs, SavedModel, Strings


class JudgePick(SavedModel):
    """
    One judge's choice between competing implementations.

    The competing-writers design is the most expensive thing this
    pipeline does — it doubles the implementation stage AND its review
    stages — and whether that cost is repaid depends entirely on whether
    both candidates actually win sometimes. Until this record existed
    that question could not be answered from anything the pipeline
    produced: ``SELECT:`` appeared in no published artifact, and the
    only way to establish that the second writer had ever won was to
    notice its name among the commit authors in merged ``main`` — an
    accident of a metadata leak, not instrumentation.

    It also makes the JUDGE auditable. A judge that systematically
    favours one family is what would make the whole race theatre, and
    that is invisible without a series of these.

    :param chunk: Module id this pick belongs to (``None`` outside a
        campaign), so a module's pull request carries only its own.
    :param stage: The judge stage's id.
    :param candidates: The competing node ids it compared, in order.
    :param selected: The node id that won and will publish.
    :param stated: What the judge's own ``SELECT:`` line named, or
        ``None`` when it never stated one. Kept SEPARATE from
        *selected* because the runner used to fall back to the first
        candidate when the line was missing or named a non-candidate.
        It now halts instead, but picks recorded before that change
        still carry the substitution, which must not read as a real
        decision.
    :param reasoning: The judge's reply, which carries its per-candidate
        assessment. The session is disposed moments later.
    :param retained: ``(node, bundle-path)`` for each candidate that did
        NOT win and was preserved, so the record says where the losing
        implementation actually lives.
    :param forfeited: ``(candidate, review stage, rounds)`` for each
        candidate withdrawn before judging because its review reached no
        consensus. Without it a reduced field reads as a full one (#47).
    :param uncontested: Only one candidate was left, so no judge ran and
        *stated* is ``None``. Not a judgment, and not a failed one.

    Read back from run state leniently, like :class:`ReviewRecord`: a
    pick without a string ``stage`` and ``selected`` is dropped.
    ``forfeited`` and ``uncontested`` are absent from state written
    before #47, which restores an ordinary contested pick.
    """

    RESTORED_AS: ClassVar[dict[str, object]] = {
        'chunk': None, 'candidates': (), 'stated': None,
    }

    chunk: str | None
    stage: str
    candidates: Strings
    selected: str
    stated: str | None
    reasoning: str = ''
    retained: Pairs = ()
    forfeited: Annotated[
        tuple[tuple[str, str, StrictInt], ...], KEPT
    ] = ()
    uncontested: StrictBool = False

    @property
    def honored(self) -> bool:
        """Whether the published winner is the one the judge named."""
        return self.stated == self.selected

    @property
    def losers(self) -> frozenset[str]:
        """
        Every candidate whose code does not ship.

        The judged candidates other than the winner, and the ones
        withdrawn before judging, which are not among *candidates*.

        :returns: Their node ids.
        """
        beaten = set(self.candidates) - {self.selected}
        withdrawn = {cand for cand, _review, _rounds in self.forfeited}
        return frozenset(beaten | withdrawn)


def _withdrawn(pick: JudgePick) -> str:
    """
    Name each candidate withdrawn before *pick*, with why.

    :param pick: The selection.
    :returns: e.g. ```impl-a` (`review-a`, no consensus after 2
        round(s))``, or ``''`` when nothing was withdrawn.
    """
    return ', '.join(
        f'`{cand}` (`{review}`, no consensus after {rounds} round(s))'
        for cand, review, rounds in pick.forfeited
    )


def retained_bundle_ref(path: str) -> str:
    """
    A retained bundle's path relative to the canonical root.

    The selection record and the PR description are published, so they
    must not carry the runner host's own directories. The full path
    stays in the console and the run state, on that host.

    :param path: The bundle's absolute path, e.g.
        ``/<canonical root>/_retained/<pipeline>/<run>/<node>.bundle``.
    :returns: ``_retained/<pipeline>/<run>/<node>.bundle``, or the file
        name alone for a bundle outside that tree.
    """
    parts = PurePosixPath(path).parts
    if RETAINED_DIR in parts:
        tail = parts[len(parts) - 1 - parts[::-1].index(RETAINED_DIR):]
        return str(PurePosixPath(*tail))
    return PurePosixPath(path).name
