"""Fenced code blocks in markdown, followed line by line.

Text the launcher reads in a plan, or rewrites before sending it to
GitHub, must leave code alone: a ``#`` line in a fence is no heading,
and an ``@`` in one is no mention.
"""

from __future__ import annotations

import re

#: A line opening (or closing) a fenced code block: up to three spaces,
#: then three or more backticks or tildes.
FENCE_RE = re.compile(r'^ {0,3}(`{3,}|~{3,})')


def fence_after(line: str, fence: str | None) -> str | None:
    """
    The fence open after *line*, given the one open before it.

    A fence closes on a run of the same character, at least as long,
    with nothing after it; an unclosed fence runs to the end.

    :param line: One line of markdown.
    :param fence: The run that opened the current fence, or ``None``
        outside one.
    :returns: The run of the fence still open, or ``None``.
    """
    match = FENCE_RE.match(line)
    if fence is None:
        return match.group(1) if match else None
    if (
        match is not None
        and match.group(1)[0] == fence[0]
        and len(match.group(1)) >= len(fence)
        and not line.strip()[len(match.group(1)):].strip()
    ):
        return None
    return fence
