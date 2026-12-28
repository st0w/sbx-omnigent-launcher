"""
GitHub mentions and closing keywords in text sent to GitHub, made inert.

Moved out of :mod:`sbx_omnigent.worktrees`, whose publishing calls it,
to keep that module from growing.
"""

from __future__ import annotations

import re

from sbx_omnigent.markdown_fences import fence_after

#: A GitHub mention: ``@`` and a user or ``org/team`` handle, not
#: preceded by a character that makes it part of something else (an
#: email address, a URL path, an already-quoted name).
_MENTION_RE = re.compile(
    r'(?<![A-Za-z0-9_.@/`\\])'
    r'@[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})(?:/[A-Za-z0-9][A-Za-z0-9._-]*)?'
    r'(?<![.-])'
)

#: A keyword GitHub closes an issue on when the pull request merges,
#: with the reference it closes: ``#12``, ``owner/repo#12`` or the
#: issue's URL.
_CLOSING_RE = re.compile(
    r'(?<![A-Za-z0-9_])'
    r'(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?):?[ \t]+'
    r'(?:[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+#[0-9]+|#[0-9]+'
    r'|https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/issues/[0-9]+)',
    re.IGNORECASE,
)

#: Spans inside a paragraph GitHub never reads mentions in: an HTML
#: comment, and an inline code span (a backtick run closed by a run of
#: the same length).
_PROTECTED_INLINE_RE = re.compile(
    r'<!--.*?-->|(?<!`)(`+)(?!`).+?(?<!`)\1(?!`)', re.DOTALL
)


def _code_span_prose(text: str, pattern: re.Pattern[str]) -> str:
    """Code-span each *pattern* match outside code and comments."""
    out: list[str] = []
    pos = 0
    for match in _PROTECTED_INLINE_RE.finditer(text):
        out.append(pattern.sub(lambda m: f'`{m.group(0)}`',
                               text[pos:match.start()]))
        out.append(match.group(0))
        pos = match.end()
    out.append(pattern.sub(lambda m: f'`{m.group(0)}`', text[pos:]))
    return ''.join(out)


def _code_span_outside_code(text: str, pattern: re.Pattern[str]) -> str:
    """
    Code-span each *pattern* match in *text*, leaving code alone.

    :param text: Markdown.
    :param pattern: What to put in code spans.
    :returns: The same markdown, every match outside fenced blocks,
        inline code and HTML comments in a code span.
    """
    out: list[str] = []
    prose: list[str] = []
    fence: str | None = None
    for line in text.splitlines(keepends=True):
        after = fence_after(line, fence)
        if fence is None and after is None:
            prose.append(line)
            continue
        if fence is None:
            out.append(_code_span_prose(''.join(prose), pattern))
            prose = []
        out.append(line)
        fence = after
    out.append(_code_span_prose(''.join(prose), pattern))
    return ''.join(out)


def neutralize_mentions(text: str) -> str:
    """
    Put every GitHub mention in *text* inside a code span (#124).

    Reviewer and verifier text reaches GitHub unchanged, and GitHub
    notifies whoever is named after an ``@``: a reviewer writing about
    the npm package ``@types/node`` notified the account ``types``.
    Nothing the pipeline writes to GitHub is meant to notify anyone, and
    GitHub reads no mentions inside code, so each one is sent wrapped in
    backticks: the same text, rendered as code.

    Left alone: fenced code blocks (an unclosed fence runs to the end),
    inline code spans, HTML comments (where the finding-id marker
    lives), email addresses and URLs. An indented code block is not
    detected; a mention in one gains visible backticks but stays
    harmless.

    :param text: Markdown about to be sent as a title or body.
    :returns: The same markdown with its mentions neutralized. Running
        it again changes nothing.
    """
    return _code_span_outside_code(text, _MENTION_RE)


def neutralize_closing_keywords(text: str) -> str:
    """
    Put every issue-closing keyword and its reference in a code span.

    Only for planner-written text copied into a pull request (its
    plan's ``Pull request text``): a ``fixes #12`` there would close
    issue 12 when the PR merges, and nobody approved that. The rest of
    a PR body keeps its keywords, since a module's summary line closes
    the module's own issue that way. GitHub reads no reference inside
    code, as with mentions.

    Left alone, as by :func:`neutralize_mentions`: fenced code blocks,
    inline code spans and HTML comments.

    :param text: Markdown about to go into a pull request.
    :returns: The same markdown with its closing keywords inert.
        Running it again changes nothing.
    """
    return _code_span_outside_code(text, _CLOSING_RE)
