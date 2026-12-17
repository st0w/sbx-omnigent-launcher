"""
Whether a GitHub review approves the final plan.

A run an agent starts is approved by a person on GitHub, not in its
session (see ``ORCHESTRATION_PLAN``, Stage 4, and decision 1). The
agent's own Omnigent account can answer an approval card and type in
the planner session, and the agent has a shell on the host, so neither
can tell the person from the agent. A review can: GitHub records which
account wrote it, the person signs in there with a second factor that
is not on the host, and the account the runner publishes with cannot
approve a pull request it opened.

So once the plan is final, the runner commits it to a pull request,
and the build starts only on a review that is ``APPROVED``, written by
the approver's numeric user id (a login can be renamed and reused), on
the very commit the runner pushed, while that commit is still the pull
request's head and its plan file is the final plan byte for byte. The
approver's latest deciding review counts, as on GitHub: a request for
changes or a dismissal after an approval withdraws it, a comment does
not. The approver's request for changes to the commit the runner pushed
is reported too: it reopens planning in the planner session.

Everything here is read from GitHub's API through ``gh``, so a field
this launcher did not ask for is ignored, and anything that is not
the expected shape reads as ``None``: never as an approval.
"""

from __future__ import annotations

import base64
import binascii
import json
from dataclasses import dataclass
from typing import Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    StrictStr,
    ValidationError,
    field_validator,
)

#: A full commit id, as GitHub gives one.
_COMMIT = r'^[0-9a-f]{40}$'

#: The review states that decide a reviewer's standing, as on GitHub.
#: ``COMMENTED`` and ``PENDING`` decide nothing.
_DECIDING = frozenset({'APPROVED', 'CHANGES_REQUESTED', 'DISMISSED'})


class ReviewAuthor(BaseModel):
    """
    Who wrote a review.

    :param id: Their numeric GitHub user id.
    :param login: Their login, for messages only: logins change.
    """

    model_config = ConfigDict(frozen=True, extra='ignore')

    id: StrictInt
    login: StrictStr


class Review(BaseModel):
    """
    One review of the plan pull request.

    :param id: The review's id.
    :param user: Its author; ``None`` for a deleted account.
    :param state: ``APPROVED``, ``CHANGES_REQUESTED``, ``COMMENTED``,
        ``DISMISSED`` or ``PENDING``.
    :param commit_id: The commit it reviewed.
    :param html_url: Its web address, recorded with the plan.
    :param body: Its text; GitHub gives ``null`` for none.
    """

    model_config = ConfigDict(frozen=True, extra='ignore')

    id: StrictInt
    user: ReviewAuthor | None
    state: StrictStr
    commit_id: StrictStr | None
    html_url: StrictStr
    body: StrictStr = ''

    @field_validator('body', mode='before')
    @classmethod
    def _no_body(cls, value: object) -> object:
        """:returns: ``''`` for GitHub's ``null``, else *value*."""
        return '' if value is None else value


class PullHead(BaseModel):
    """
    The commit a pull request's branch points at.

    :param sha: Its full id.
    """

    model_config = ConfigDict(frozen=True, extra='ignore')

    sha: StrictStr = Field(pattern=_COMMIT)


class PlanPull(BaseModel):
    """
    The plan pull request.

    :param state: ``open`` or ``closed``.
    :param head: Its branch's commit.
    """

    model_config = ConfigDict(frozen=True, extra='ignore')

    state: StrictStr
    head: PullHead


class OpenPull(BaseModel):
    """
    A pull request found open for a branch.

    :param number: Its number.
    :param html_url: Its web address.
    """

    model_config = ConfigDict(frozen=True, extra='ignore')

    number: StrictInt = Field(gt=0)
    html_url: StrictStr


class _PlanFile(BaseModel):
    """A file as GitHub's contents API gives one."""

    model_config = ConfigDict(frozen=True, extra='ignore')

    type: Literal['file']
    encoding: Literal['base64']
    content: StrictStr


@dataclass(frozen=True)
class Verdict:
    """
    What the reviews say about the plan.

    :param review: The review that approves it, if one does.
    :param reason: Why the reviews cannot approve it as things stand,
        for the status record; ``None`` while it simply waits.
    :param changes: The approver's request for changes to this very
        commit, which reopens planning; ``None`` when there is none.
    """

    review: Review | None = None
    reason: str | None = None
    changes: Review | None = None


def parse_reviews(text: str) -> list[Review] | None:
    """
    Read ``gh api --paginate --jq '.[]'`` of a pull request's reviews.

    :param text: One JSON object per line, oldest first.
    :returns: The reviews, or ``None`` when any line is not a review.
    """
    reviews = []
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            reviews.append(Review.model_validate_json(line))
        except ValidationError:
            return None
    return reviews


def parse_pull(text: str) -> PlanPull | None:
    """
    Read ``gh api repos/<slug>/pulls/<number>``.

    :param text: The pull request as JSON.
    :returns: It, or ``None`` when it is not that shape.
    """
    try:
        return PlanPull.model_validate_json(text)
    except ValidationError:
        return None


def parse_open_pulls(text: str) -> list[OpenPull] | None:
    """
    Read ``gh api repos/<slug>/pulls?head=<owner>:<branch>&state=open``.

    :param text: The pull requests as a JSON array.
    :returns: Them, or ``None`` when the answer is not that shape.
    """
    try:
        raw = json.loads(text)
    except ValueError:
        return None
    if not isinstance(raw, list):
        return None
    try:
        return [OpenPull.model_validate(item) for item in raw]
    except ValidationError:
        return None


def parse_plan_file(text: str) -> bytes | None:
    """
    Read ``gh api repos/<slug>/contents/<path>?ref=<commit>``.

    :param text: The file as JSON.
    :returns: Its bytes, or ``None`` for a folder, a link, or anything
        else that is not a file's content.
    """
    try:
        found = _PlanFile.model_validate_json(text)
    except ValidationError:
        return None
    try:
        # GitHub wraps the content in lines; nothing else may be there.
        return base64.b64decode(''.join(found.content.split()), validate=True)
    except binascii.Error:
        return None


def verdict(
    *,
    pull: PlanPull,
    reviews: list[Review],
    plan_file: bytes | None,
    approver: int,
    commit: str,
    plan: str,
) -> Verdict:
    """
    Whether the reviews approve *plan*, as the runner committed it.

    :param pull: The plan pull request.
    :param reviews: Its reviews, oldest first.
    :param plan_file: The plan file at *commit*, or ``None`` when
        there is none.
    :param approver: The numeric GitHub user id whose approval counts.
    :param commit: The commit the runner pushed last.
    :param plan: The final plan.
    :returns: The approving review, or why there is none.
    :raises ValueError: When *approver* is not a positive id.
    """
    if approver <= 0:
        raise ValueError(f'the approver must be a GitHub user id, not '
                         f'{approver}')
    if pull.state != 'open':
        return Verdict(reason='the plan pull request is closed')
    if pull.head.sha != commit:
        return Verdict(reason=(
            f'the plan pull request is at {pull.head.sha[:12]}, a commit '
            f'the runner did not push'
        ))
    if plan_file != plan.encode():
        return Verdict(reason=(
            'the plan file on the pull request is not the final plan'
        ))
    latest = _latest_decision(reviews, approver)
    if (
        latest is not None
        and latest.state == 'CHANGES_REQUESTED'
        and latest.commit_id == commit
    ):
        return Verdict(changes=latest)
    if latest is None or latest.state != 'APPROVED':
        return Verdict()
    if latest.commit_id != commit:
        return Verdict(reason=(
            'the approval is of an earlier commit: approve the plan as '
            'it stands'
        ))
    return Verdict(review=latest)


def still_approved(
    *,
    reviews: list[Review],
    plan_file: bytes | None,
    review: int,
    approver: int,
    commit: str,
    plan: str,
) -> str | None:
    """
    Whether an approval taken earlier still approves *plan*.

    A resumed run checks the approval its plan was built on once more:
    the approver's latest deciding review must still be that approval,
    of that commit, and the plan file there must be the plan resumed.
    The pull request was closed once the approval was taken, so its
    state and head say nothing here.

    :param reviews: The pull request's reviews, oldest first.
    :param plan_file: The plan file at *commit*, or ``None`` when
        there is none.
    :param review: The approving review's id, as recorded.
    :param approver: The numeric GitHub user id whose approval counts.
    :param commit: The commit it approved, as recorded.
    :param plan: The plan the resumed run would build on.
    :returns: ``None`` when it still approves the plan; else why not.
    """
    latest = _latest_decision(reviews, approver)
    if latest is None or latest.id != review:
        return (
            "the approver's last review of the plan pull request is not "
            'the approval recorded'
        )
    if latest.state != 'APPROVED' or latest.commit_id != commit:
        return 'the approval recorded no longer approves its commit'
    if plan_file != plan.encode():
        return (
            'the plan file at the approved commit is not the plan this '
            'run would build on'
        )
    return None


def _latest_decision(reviews: list[Review], approver: int) -> Review | None:
    """
    The approver's latest review that decides their standing.

    :param reviews: The reviews, oldest first.
    :param approver: The approver's numeric user id.
    :returns: That review, or ``None`` when they have decided nothing.
    """
    deciding = [
        r for r in reviews
        if r.user is not None and r.user.id == approver
        and r.state in _DECIDING
    ]
    return deciding[-1] if deciding else None
