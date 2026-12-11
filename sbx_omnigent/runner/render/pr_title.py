"""
A single pass's pull-request title, from its plan or its task.

A campaign module's PR is titled with the module's own title. A single
pass had nothing after ``[pipeline] <name>``, so every PR a pipeline
opened read the same in GitHub's list. The planner now opens its plan
with a one-line heading naming the change; the plan of record is what
the human approved, so that heading is a title they have already read.
A plan without one, or a pipeline with no planner, falls back to the
first line of the task, which the operator wrote.
"""

from __future__ import annotations

import re

TITLE_LIMIT = 72
"""The most characters of a description a title keeps."""

_HEADING = re.compile(r'#[ \t]+(.*)')
_CLOSING = re.compile(r'(?:^|\s)#+$')


def run_title(name: str, *, plan: str | None, task: str | None) -> str:
    """
    The title of a single pass's pull request.

    :param name: The pipeline's name.
    :param plan: The plan of record, or ``None`` when there is none.
    :param task: The pipeline's task, or ``None`` when there is none.
    :returns: ``[pipeline] <name>: <description>``, or
        ``[pipeline] <name>`` when neither gives a description.
    """
    what = plan_title(plan) or task_title(task)
    return f'[pipeline] {name}: {what}' if what else f'[pipeline] {name}'


def plan_title(plan: str | None) -> str | None:
    """
    The heading a plan opens with.

    Only a level-one heading on the plan's first non-blank line counts.
    A planner that opens with prose, or with a section such as
    ``## Files``, has given no title, and a heading found further down
    would more likely be a section than a name for the change.

    :param plan: The plan of record, or ``None``.
    :returns: The heading's text, cleaned and capped, or ``None``.
    """
    line = _first_line(plan)
    if line is None:
        return None
    match = _HEADING.fullmatch(line)
    return _cleaned(match.group(1)) if match else None


def task_title(task: str | None) -> str | None:
    """
    The first line of a task, as a title.

    :param task: The pipeline's task, or ``None``.
    :returns: Its first non-blank line, a heading's text when it is
        one, cleaned and capped; ``None`` when there is no such line.
    """
    line = _first_line(task)
    if line is None:
        return None
    match = _HEADING.fullmatch(line)
    return _cleaned(match.group(1) if match else line)


def _first_line(text: str | None) -> str | None:
    """
    The first line of *text* that is not blank, stripped.

    :param text: Any text, or ``None``.
    :returns: The line, or ``None`` when there is none.
    """
    for line in (text or '').splitlines():
        if line.strip():
            return line.strip()
    return None


def _cleaned(text: str) -> str | None:
    """
    A heading's text, made safe and short enough for a title.

    A closing run of hashes is dropped, as Markdown does. Runs of
    spacing become one space. Characters that do not print are dropped:
    the plan is an agent's text, and an invisible right-to-left
    override would show a reviewer a title that reads differently from
    what GitHub stores.

    :param text: The heading's text.
    :returns: The title, cut to :data:`TITLE_LIMIT` with an ellipsis,
        or ``None`` when nothing is left.
    """
    words = ' '.join(_CLOSING.sub('', text.strip()).split())
    visible = ''.join(c for c in words if c.isprintable())
    title = ' '.join(visible.split())
    if not title:
        return None
    if len(title) <= TITLE_LIMIT:
        return title
    return title[: TITLE_LIMIT - 1].rstrip() + '…'
