"""
Where a plan's approval on GitHub is, as the run keeps it.

With ``--plan-approval github`` the approval itself lives on GitHub:
the approver's review of the plan pull request. The run keeps only
where to find it, so the plan of record's commit can link it and a
resumed run can check it again there before building on the plan (see
:mod:`~sbx_omnigent.runner.plan_approval.resumed`). A record in the run
state proves nothing alone: whoever can write the state could write
one.
"""

from __future__ import annotations

from dataclasses import dataclass

from pydantic import Field, StrictInt, StrictStr

from sbx_omnigent.runner.records.saved import SavedModel


class ApprovedPlan(SavedModel):
    """
    The review that approved a plan, and what it approved.

    :param review: The review's id.
    :param url: Its web address.
    :param pull: The plan pull request's number.
    :param commit: The commit the review approved, which holds the plan.
    :param approver: The numeric GitHub user id that wrote it.
    """

    review: StrictInt = Field(gt=0)
    url: StrictStr = Field(min_length=1)
    pull: StrictInt = Field(gt=0)
    commit: StrictStr = Field(pattern=r'^[0-9a-f]{40}$')
    approver: StrictInt = Field(gt=0)


@dataclass(frozen=True)
class ChangesAsked:
    """
    The approver's request for changes, which reopens planning.

    :param text: What they wrote with it; ``''`` for nothing.
    """

    text: str


def approval_note(approved: ApprovedPlan) -> str:
    """
    The line the plan of record's commit names its approval with.

    :param approved: The approval.
    :returns: The line.
    """
    return (
        f'Approved on GitHub by user {approved.approver} in '
        f'{approved.url}, at commit {approved.commit}.'
    )
