"""The publish repository's issues, as the runner reads them.

Filing reads the tracker for two things: whether an issue already
carries a marker, so nothing is filed twice, and which issue that is,
so a resumed run's pull request can list the issues an earlier attempt
filed. Every issue is read, OPEN and CLOSED. Closed ones matter most:
an issue a human closed is a finding they have dealt with, and
re-filing it next run is the one behaviour that would make the tracker
worthless.
"""

from __future__ import annotations

import json
from collections.abc import Iterable

from pydantic import BaseModel, ConfigDict, StrictStr, ValidationError


class TrackedIssue(BaseModel):
    """
    One issue on the publish repository.

    :param url: Its web address.
    :param title: Its title.
    :param body: Its body, where the runner's markers are.

    Read from ``gh``'s output, so a field this launcher did not ask for
    is ignored.
    """

    model_config = ConfigDict(frozen=True, extra='ignore')

    url: StrictStr
    title: StrictStr
    body: StrictStr


def parse_issue_list(text: str) -> list[TrackedIssue] | None:
    """
    Read ``gh issue list --json url,title,body``.

    :param text: The command's output: a JSON array of objects.
    :returns: The issues, or ``None`` when the output is not that
        shape. ``None`` is NOT the same as empty: empty means file
        everything, unreadable means file NOTHING, since filing blind
        is how a tracker fills with duplicates.
    """
    try:
        raw = json.loads(text)
    except ValueError:
        return None
    if not isinstance(raw, list):
        return None
    try:
        return [TrackedIssue.model_validate(item) for item in raw]
    except ValidationError:
        return None


def find_issue(
    issues: Iterable[TrackedIssue], marker: str
) -> TrackedIssue | None:
    """
    The first issue whose body carries *marker*.

    :param issues: The tracker's issues.
    :param marker: An exact marker line, such as a finding's.
    :returns: The issue, or ``None`` when none carries it.
    """
    return next((i for i in issues if marker in i.body), None)
