"""
A plan settled in an earlier attempt, taken to approval on a resume.

A resume restarts a planning stage that did not finish, in a new
session, and the planner plans from scratch. That threw away plans a
human had already settled: live on 2026-12-27, a plan agreed over an
hour and passed by its check was refused at GitHub on its way to
approval, and the only way on was to plan it again.

So the run records which version was settled, and the disputes it was
accepted over, the moment the plan is final and before it goes on to
the final gate. A resume whose planner did not finish takes that
version straight to approval.

Runs from before that record can still prove a version settled: every
check of the plan has a last round that found no dispute, and that
round's turn carries the version's exact text, since a plan check is
given the whole plan. A plan accepted as is over a dispute cannot be
proven that way, and is planned again.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from pydantic import Field, StrictInt

from sbx_omnigent.runner.plan_approval.versions import PlanVersion
from sbx_omnigent.runner.prompts.checks import _CHECK_VERDICT
from sbx_omnigent.runner.records.reviews import ReviewRecord
from sbx_omnigent.runner.records.saved import Pairs, SavedModel


class SettledPlan(SavedModel):
    """
    Which version of a plan was final, as the run state keeps it.

    :param number: The version's number in the plan's history.
    :param accepted: ``(check, claim)`` for each dispute it was
        accepted over as is; empty when its checks found none.

    Read back from run state, a record without a whole number is
    dropped.
    """

    number: StrictInt = Field(gt=0)
    accepted: Pairs = ()


@dataclass(frozen=True)
class Settled:
    """
    A version a resume takes to approval without planning again.

    :param version: The version, from the plan's history.
    :param accepted: ``(check, claim)`` for each dispute it was
        accepted over.
    :param proof: ``'recorded'`` when the run recorded it settled,
        ``'checked'`` when its checks' rounds prove it.
    """

    version: PlanVersion
    accepted: tuple[tuple[str, str], ...]
    proof: str


def settled_version(
    versions: Sequence[PlanVersion],
    mark: SettledPlan | None,
    *,
    checks: Sequence[str],
    reviews: Sequence[ReviewRecord],
) -> Settled | None:
    """
    The version of a plan that was final, when it can be told.

    :param versions: The plan's accepted versions, oldest first.
    :param mark: The settled version the run recorded, if any.
    :param checks: The ids of the checks that name the plan.
    :param reviews: The run's review records, check rounds included.
    :returns: The settled version, or ``None`` when none is recorded
        and none can be proven.
    """
    if mark is not None:
        for version in versions:
            if version.number == mark.number:
                return Settled(version, mark.accepted, 'recorded')
        return None
    if not versions or not checks:
        return None
    latest = versions[-1]
    if all(_passed(latest, check, reviews) for check in checks):
        return Settled(latest, (), 'checked')
    return None


def _passed(
    version: PlanVersion, check: str, reviews: Sequence[ReviewRecord]
) -> bool:
    """
    Whether *check*'s last round found no dispute in *version*.

    :param version: The version.
    :param check: The check's id.
    :param reviews: The run's review records.
    :returns: Whether that round found no dispute, and its turn carried
        the version's exact text.
    """
    rounds = [r for r in reviews if r.stage == check]
    if not rounds or rounds[-1].verdict != _CHECK_VERDICT:
        return False
    turn = '\n'.join(text for _role, text in rounds[-1].turns)
    return version.text in turn
