"""The approved plan's ``Pull request text`` as a PR body section.

The section is planner-written text going into a public pull request,
so it is copied as markdown and never interpreted. Mentions are made
inert when any body is sent (:func:`neutralize_mentions`); this adds
the one thing a pull request acts on that a committed plan file does
not: a closing keyword would close an issue when the PR merges.
"""

from __future__ import annotations

from sbx_omnigent.github_mentions import neutralize_closing_keywords
from sbx_omnigent.markdown_fences import fence_after

#: The section's heading in the pull request.
PR_TEXT_HEADING = (
    '## What this pull request must say (from the approved plan)'
)

#: Most characters of the plan's text a pull request carries. GitHub
#: rejects a body over about 65,000, and the captured verification
#: output needs most of that.
PR_TEXT_CHARS = 8_000


def _capped(text: str, limit: int) -> tuple[str, bool]:
    """
    *text* cut at a line boundary to at most *limit* characters.

    A fence still open at the cut is closed, or it would swallow the
    rest of the pull request as code.

    :param text: The section.
    :param limit: Most characters to keep.
    :returns: ``(text, whether it was cut)``.
    """
    if len(text) <= limit:
        return text, False
    kept: list[str] = []
    size = 0
    fence: str | None = None
    for line in text.splitlines():
        size += len(line) + 1
        if size > limit:
            break
        kept.append(line)
        fence = fence_after(line, fence)
    if fence is not None:
        kept.append(fence)
    return '\n'.join(kept), True


def pr_text_lines(text: str | None, plan_doc: str | None) -> list[str]:
    """
    The pull request's copy of its plan's ``Pull request text``.

    :param text: The section, from
        :func:`sbx_omnigent.runner.parsing.pr_text.pr_text_section`,
        or ``None``.
    :param plan_doc: Repo path of the plan, if committed.
    :returns: Lines to put after the summary, each block followed by
        a blank line; empty when there is no text.
    """
    if not text:
        return []
    where = f'`{plan_doc}`' if plan_doc else 'the approved plan'
    body, cut = _capped(text, PR_TEXT_CHARS)
    lines = [
        PR_TEXT_HEADING,
        '',
        f'Copied word for word from {where}, except that mentions and '
        f'issue-closing keywords (closes, fixes, resolves) are shown as '
        f'code, so nothing here notifies anyone or closes an issue.',
        '',
        neutralize_closing_keywords(body),
        '',
    ]
    if cut:
        lines += [
            f'_Cut at {PR_TEXT_CHARS:,} characters: the whole section is '
            f'in {where}._',
            '',
        ]
    return lines
