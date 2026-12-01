"""Short constructors for the run-state records tests build often.

The records are pydantic models, which take keyword arguments only;
these keep a test's table of dispositions or plan versions readable.
"""

from __future__ import annotations

from pydantic import ValidationError

from sbx_omnigent.runner.parsing.dispositions import Disposition
from sbx_omnigent.runner.plan_approval.versions import PlanVersion
from sbx_omnigent.runner.records.saved import FROM_STATE, SavedModel


def disposition(verdict: str, reason: str = '') -> Disposition:
    """:returns: A verifier's conclusion about one finding."""
    return Disposition(verdict=verdict, reason=reason)


def plan_version(number: int, text: str, source: str) -> PlanVersion:
    """:returns: One accepted version of a plan."""
    return PlanVersion(number=number, text=text, source=source)


def restored[R: SavedModel](model: type[R], raw: object) -> R | None:
    """
    Read one record back as a resume would.

    :param model: The record's class.
    :param raw: The record as the state file holds it.
    :returns: The record, or ``None`` when a resume would drop it.
    """
    try:
        return model.model_validate(raw, context=FROM_STATE)
    except ValidationError:
        return None
