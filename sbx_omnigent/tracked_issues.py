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
from dataclasses import dataclass


@dataclass(frozen=True)
class TrackedIssue:
    """
    One issue on the publish repository.

    :param url: Its web address.
    :param title: Its title.
    :param body: Its body, where the runner's markers are.
    """

    url: str
    title: str
    body: str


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
    issues: list[TrackedIssue] = []
    for item in raw:
        if not isinstance(item, dict):
            return None
        fields = (item.get('url'), item.get('title'), item.get('body'))
        if not all(isinstance(field, str) for field in fields):
            return None
        url, title, body = fields
        issues.append(TrackedIssue(str(url), str(title), str(body)))
    return issues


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
