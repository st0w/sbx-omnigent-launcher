"""Exact edits to a stored plan, applied by the runner, never guessed.

After a check disputes a version of the plan, the planner proposes its
changes. A change written as prose had the planner write the whole plan
out again, and every rewrite could drop or reword anything in it. So a
planner proposes each change as an exact edit to the version that was
checked. The human approves the edits; the runner applies them, and
every passage they do not touch stays byte for byte as it was.

Two kinds, in the same block shape::

    <<<<<<< FIND
    the exact passage, as it stands in the plan
    =======
    what replaces it (empty deletes it)
    >>>>>>> REPLACE

    <<<<<<< SECTION
    ## 4. Storage
    =======
    ## 4. Storage
    the whole new section, heading included
    >>>>>>> REPLACE

A ``FIND`` passage has to occur exactly once in the plan. A ``SECTION``
names one heading line exactly; the section runs to the next heading of
the same or a higher level. An edit that does not match is refused back
to the planner with the reason: the runner never guesses which passage
was meant.
"""

from __future__ import annotations

import itertools
import re
from dataclasses import dataclass

#: The line that opens an edit, and its kind.
_OPEN_RE = re.compile(r'^<<<<<<< (FIND|SECTION)[ \t]*$')

#: The line between the old text and the new.
_SPLIT = '======='

#: The line that closes an edit.
_CLOSE_RE = re.compile(r'^>>>>>>> REPLACE[ \t]*$')

#: A markdown heading line, and its level.
_HEADING_RE = re.compile(r'^(#{1,6})[ \t]+\S')

#: A line that opens or closes a fenced code block.
_FENCE_RE = re.compile(r'^[ \t]{0,3}(`{3,}|~{3,})')


@dataclass(frozen=True)
class PlanEdit:
    """
    One exact edit to a plan.

    :param kind: ``'FIND'`` for a passage, ``'SECTION'`` for a section
        named by its heading line.
    :param old: The passage, or the heading line.
    :param new: What replaces it.
    """

    kind: str
    old: str
    new: str


class EditsRefused(Exception):
    """
    Edits that could not be applied exactly, and why.

    :param reasons: One line per edit that did not apply.
    """

    def __init__(self, reasons: list[str]) -> None:
        super().__init__('; '.join(reasons))
        self.reasons = reasons


def parse_edits(text: str | None) -> list[PlanEdit]:
    """
    The edits a message proposes, in order.

    :param text: A planner message.
    :returns: Its edits; empty when it has none.
    :raises EditsRefused: When an edit is opened and never finished.
    """
    if not text:
        return []
    edits: list[PlanEdit] = []
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        opened = _OPEN_RE.match(lines[i])
        if opened is None:
            i += 1
            continue
        edit, i = _read_block(lines, i + 1, opened.group(1), len(edits) + 1)
        edits.append(edit)
    return edits


def _read_block(
    lines: list[str], start: int, kind: str, number: int
) -> tuple[PlanEdit, int]:
    """
    Read one edit's old and new text.

    :param lines: The message's lines.
    :param start: The line after the opening one.
    :param kind: ``'FIND'`` or ``'SECTION'``.
    :param number: The edit's number, for a refusal.
    :returns: The edit, and the line after its closing one.
    :raises EditsRefused: When the block has no separator or no close.
    """
    split = next(
        (j for j in range(start, len(lines)) if lines[j].strip() == _SPLIT),
        None,
    )
    if split is None:
        raise EditsRefused(
            [f'edit {number} ({kind}) has no "{_SPLIT}" line between the '
             f'old text and the new']
        )
    close = next(
        (j for j in range(split + 1, len(lines)) if _CLOSE_RE.match(lines[j])),
        None,
    )
    if close is None:
        raise EditsRefused(
            [f'edit {number} ({kind}) never ends: no ">>>>>>> REPLACE" line']
        )
    edit = PlanEdit(
        kind=kind,
        old='\n'.join(lines[start:split]),
        new='\n'.join(lines[split + 1:close]),
    )
    return edit, close + 1


def apply_edits(plan: str, edits: list[PlanEdit]) -> str:
    """
    Apply *edits* to *plan*, all of them or none.

    Every edit is located in *plan* as it stands, before any is
    applied, so their order does not matter and one edit can never
    match text another one wrote.

    :param plan: The version being edited.
    :param edits: The edits.
    :returns: The edited plan. Every passage no edit touches is
        unchanged.
    :raises EditsRefused: When any edit does not match exactly once,
        or two edits touch the same text.
    """
    spans: list[tuple[int, int, str, int]] = []
    reasons: list[str] = []
    for number, edit in enumerate(edits, start=1):
        try:
            start, end, new = _locate(plan, edit, number)
        except EditsRefused as exc:
            reasons += exc.reasons
            continue
        spans.append((start, end, new, number))
    spans.sort()
    for (_s1, end1, _n1, a), (start2, _e2, _n2, b) in itertools.pairwise(
        spans
    ):
        if start2 < end1:
            reasons.append(f'edits {a} and {b} change the same text')
    if reasons:
        raise EditsRefused(reasons)
    out: list[str] = []
    cursor = 0
    for start, end, new, _number in spans:
        out += [plan[cursor:start], new]
        cursor = end
    out.append(plan[cursor:])
    return ''.join(out)


def _locate(plan: str, edit: PlanEdit, number: int) -> tuple[int, int, str]:
    """
    Where one edit applies, and the text it puts there.

    :param plan: The version being edited.
    :param edit: The edit.
    :param number: Its number, for a refusal.
    :returns: ``(start, end, replacement)``.
    :raises EditsRefused: When it does not match exactly once.
    """
    if edit.kind == 'SECTION':
        return _locate_section(plan, edit, number)
    if not edit.old.strip():
        raise EditsRefused([f'edit {number} (FIND) has no text to find'])
    count = plan.count(edit.old)
    if count != 1:
        raise EditsRefused([
            f'edit {number} (FIND): the passage '
            + (
                'is not in the plan, exactly as written'
                if count == 0
                else f'occurs {count} times; include more of the text '
                'around it so it occurs once'
            )
            + f': {_first_line(edit.old)!r}'
        ])
    start = plan.index(edit.old)
    return start, start + len(edit.old), edit.new


def _locate_section(
    plan: str, edit: PlanEdit, number: int
) -> tuple[int, int, str]:
    """
    Where a section runs, and the text that replaces it.

    The replacement keeps the blank lines that ended the section, so
    the heading after it is not run into the new text.

    :param plan: The version being edited.
    :param edit: A ``SECTION`` edit.
    :param number: Its number, for a refusal.
    :returns: ``(start, end, replacement)``.
    :raises EditsRefused: When the heading is not one heading line of
        the plan.
    """
    heading = edit.old.strip('\n')
    level = _HEADING_RE.match(heading)
    if level is None or '\n' in heading:
        raise EditsRefused([
            f'edit {number} (SECTION) must name one markdown heading line, '
            f'such as "## 4. Storage": {_first_line(edit.old)!r}'
        ])
    headings = _headings(plan)
    found = [h for h in headings if h[2] == heading]
    if len(found) != 1:
        raise EditsRefused([
            f'edit {number} (SECTION): the heading '
            + ('is not in the plan' if not found
               else f'occurs {len(found)} times')
            + f': {heading!r}'
        ])
    start, depth, _text = found[0]
    end = next(
        (pos for pos, d, _t in headings if pos > start and d <= depth),
        len(plan),
    )
    section = plan[start:end]
    tail = section[len(section.rstrip()):]
    return start, end, edit.new.rstrip() + tail


def _headings(plan: str) -> list[tuple[int, int, str]]:
    """
    Every heading line of a plan, outside its code blocks.

    :param plan: The plan.
    :returns: ``(offset, level, line)`` for each heading, in order.
    """
    found: list[tuple[int, int, str]] = []
    fence: str | None = None
    offset = 0
    for line in plan.splitlines(keepends=True):
        bare = line.rstrip('\r\n')
        marker = _FENCE_RE.match(bare)
        if marker is not None:
            mark = marker.group(1)
            if fence is None:
                fence = mark[0] * len(mark)
            elif mark.startswith(fence):
                fence = None
        elif fence is None and (heading := _HEADING_RE.match(bare)):
            found.append((offset, len(heading.group(1)), bare))
        offset += len(line)
    return found


def _first_line(text: str) -> str:
    """:returns: The first non-blank line of *text*, cut to 80 chars."""
    line = next((ln for ln in text.splitlines() if ln.strip()), '')
    return line[:80]
