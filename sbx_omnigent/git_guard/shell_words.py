"""
Splitting a shell command into words and control operators.

Not a shell parser: just enough to find each command's words. Heredoc
bodies are dropped, since they are data, and so are the file-descriptor
numbers written against a redirection (the ``2`` of ``2>&1``), which
are not arguments.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Sequence

#: The characters shlex groups into operator tokens.
PUNCTUATION = '();<>|&\n'
REDIRECTION_CHARS = frozenset('<>&')

#: A file-descriptor number written directly against a redirection
#: operator: the ``2`` of ``2>/dev/null``, ``2>&1``, ``0<input``. Only
#: when it starts a word and nothing separates it from the operator:
#: ``git branch 2 > out`` passes ``2`` as an argument, so that digit
#: must stay.
FD_BEFORE_REDIRECT = re.compile(
    r'(?:^|(?<=[\s;&|(]))\d+(?=[<>])', re.MULTILINE
)
HEREDOC_START = re.compile(
    r'(?<!<)<<(?!<)(-?)\s*([\'"]?)([A-Za-z_][A-Za-z0-9_]*)\2'
)


def _body_end(lines: Sequence[str], start: int, match: re.Match[str]) -> int:
    """
    The index of the line after a heredoc's terminator.

    :param lines: The command's lines.
    :param start: The first line of the body.
    :param match: The heredoc's ``<<TAG`` marker.
    :returns: The line after the terminator, or ``start`` when no
        terminator follows, so a shift operator such as ``x << y``
        inside a quoted string does not swallow the rest.
    """
    tag, strip_tabs = match.group(3), match.group(1) == '-'
    for index in range(start, len(lines)):
        line = lines[index].lstrip('\t') if strip_tabs else lines[index]
        if line == tag:
            return index + 1
    return start


def strip_heredoc_bodies(command: str) -> str:
    """
    Drop heredoc bodies, which are data rather than commands.

    So a commit message that mentions ``git stash``, written with a
    heredoc, is not refused.

    :param command: The whole command.
    :returns: The command without its heredoc bodies.
    """
    lines = command.split('\n')
    kept: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        kept.append(line)
        i += 1
        for match in HEREDOC_START.finditer(line):
            i = _body_end(lines, i, match)
    return '\n'.join(kept)


def prepare(command: str) -> str:
    """
    The command as :func:`tokenize` should see it.

    Heredoc bodies go, a backtick becomes a command separator (what it
    quotes runs as a command), and file-descriptor numbers go.

    :param command: The whole command.
    :returns: The text to split.
    """
    text = strip_heredoc_bodies(command).replace('`', ' ; ')
    return FD_BEFORE_REDIRECT.sub('', text)


def tokenize(text: str) -> list[str]:
    """
    Split prepared text into words and operators, as a shell would.

    :param text: Text from :func:`prepare`.
    :returns: The tokens; each run of operator characters is one.
    :raises ValueError: On an unbalanced quote.
    """
    lexer = shlex.shlex(text, posix=True, punctuation_chars=PUNCTUATION)
    lexer.whitespace = ' \t\r'
    lexer.whitespace_split = True
    lexer.commenters = ''
    return list(lexer)


def is_operator(token: str) -> bool:
    """
    Whether a token is a control or redirection operator.

    :param token: One token from :func:`tokenize`.
    :returns: True when it is made of operator characters only.
    """
    return bool(token) and all(char in PUNCTUATION for char in token)


def is_redirection(token: str) -> bool:
    """
    Whether a token is a redirection operator, such as ``>`` or ``>&``.

    :param token: One token from :func:`tokenize`.
    :returns: True for a redirection, False for ``&&``, ``|`` or ``;``.
    """
    return (
        is_operator(token)
        and set(token) <= REDIRECTION_CHARS
        and ('<' in token or '>' in token)
    )


def words_until_operator(tokens: Sequence[str], start: int) -> list[str]:
    """
    A command's arguments: every word up to the next control operator.

    Redirections and their targets are not arguments, so they are left
    out. Counting them made ``git branch --show-current 2>/dev/null``
    look like ``git branch`` naming a new branch.

    :param tokens: Every token of the command line.
    :param start: The index of the first argument.
    :returns: The arguments.
    """
    words: list[str] = []
    expecting_target = False
    for token in tokens[start:]:
        if expecting_target:
            expecting_target = False
            if not is_operator(token):
                continue
        if is_redirection(token):
            expecting_target = True
            continue
        if is_operator(token):
            break
        words.append(token)
    return words
