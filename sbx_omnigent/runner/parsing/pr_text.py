"""The approved plan's ``Pull request text``, for its pull request.

A brief can require a pull request to state things: which existing
tests changed and why, what the live run must confirm. The planner
writes those statements under a ``Pull request text`` heading, and
the launcher copies that section into the PR. Before this, nothing
carried them from the plan to the PR: a campaign's two PRs said none
of what their plans required, and the text was added by hand.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from sbx_omnigent.markdown_fences import fence_after
from sbx_omnigent.runner.parsing.decisions import _DECISIONS_HEADER_RE
from sbx_omnigent.runner.parsing.plans import _SUBTASKS_HEADER_RE

#: An ATX heading: its ``#`` run, then its text, without a closing run.
_HEADING_RE = re.compile(r'^ {0,3}(#{1,6})[ \t]+(.*?)(?:[ \t]+#+)?[ \t]*$')

#: The section's title. Planners number their sections, so ``12.`` or
#: ``12)`` may lead it; anything else must match exactly.
_TITLE_RE = re.compile(
    r'(?:[0-9]+(?:\.[0-9]+)*[.)][ \t]+)?pull request text', re.IGNORECASE
)


@dataclass(frozen=True)
class _Heading:
    """A heading in the plan: its line, its level and its text."""

    line: int
    level: int
    text: str


def _headings(lines: list[str]) -> list[_Heading]:
    """
    Every heading in *lines*, in order, outside fenced code.

    The ``SUBTASKS:`` and ``DECISIONS FOR LATER MODULES:`` blocks a
    plan ends with are plain lines, so each counts as a heading at
    level 0: it ends any section, and a ``Pull request text`` section
    just before one never swallows it.

    :param lines: The plan's lines.
    :returns: Its headings; a ``#`` line inside a fence is none.
    """
    found: list[_Heading] = []
    fence: str | None = None
    for index, line in enumerate(lines):
        before, fence = fence, fence_after(line, fence)
        if before is not None or fence is not None:
            continue  # a fence line, or code inside one
        if _SUBTASKS_HEADER_RE.match(line) or _DECISIONS_HEADER_RE.match(
            line
        ):
            found.append(_Heading(index, 0, ''))
            continue
        match = _HEADING_RE.match(line)
        if match is not None:
            found.append(_Heading(index, len(match.group(1)), match.group(2)))
    return found


def _body(
    lines: list[str], headings: list[_Heading], start: _Heading
) -> str:
    """
    The text under *start*, to the next heading of its level or higher.

    :param lines: The plan's lines.
    :param headings: Its headings.
    :param start: The heading whose section to take.
    :returns: The section without its heading, blank edges removed.
    """
    end = next(
        (h.line for h in headings
         if h.line > start.line and h.level <= start.level),
        len(lines),
    )
    return '\n'.join(lines[start.line + 1:end]).strip('\n')


def _module_heading(
    headings: list[_Heading], section: _Heading, module_id: str
) -> _Heading | None:
    """
    The subsection of *section* headed with ``[module-id]``, if any.

    Planners head a module's subsection as ``### `[k8s-paging]```, and
    may add text after it, so the id is looked for anywhere in the
    heading, with or without backticks.

    :param headings: The plan's headings.
    :param section: The ``Pull request text`` heading.
    :param module_id: The module publishing.
    :returns: Its subsection's heading, or ``None``.
    """
    tag = f'[{module_id.lower()}]'
    for heading in headings:
        if heading.line <= section.line:
            continue
        if heading.level <= section.level:
            return None  # past the section
        if tag in heading.text.replace('`', '').lower():
            return heading
    return None


def pr_text_section(
    plan: str | None, module_id: str | None = None
) -> str | None:
    """
    What the approved plan says *module_id*'s pull request must state.

    The first heading titled ``Pull request text`` (any level and
    case, an optional section number before it) opens the section; it
    runs to the next heading of its level or higher. Headings inside
    fenced code count for neither. A module's own subsection, headed
    with ``[module-id]``, is taken alone when there is one; otherwise
    the whole section is.

    :param plan: The approved plan, or ``None``.
    :param module_id: The module publishing, or ``None`` outside a
        campaign.
    :returns: The text as written, or ``None`` when there is none.
    """
    if not plan:
        return None
    lines = plan.splitlines()
    headings = _headings(lines)
    section = next(
        (h for h in headings if _TITLE_RE.fullmatch(h.text.strip())), None
    )
    if section is None:
        return None
    own = (
        _module_heading(headings, section, module_id) if module_id else None
    )
    text = _body(lines, headings, own or section)
    return text if text.strip() else None
