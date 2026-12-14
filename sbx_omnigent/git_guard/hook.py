"""
The hook's entry point: read Claude Code's request, deny a git write.

Claude Code sends a PreToolUse request as JSON on standard input. When
the Bash command would change git state, the hook prints a ``deny``
decision with the reason; otherwise it prints nothing and Claude
Code's usual permission flow decides. It never answers ``allow``,
which would skip that flow's prompt.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import TextIO

from sbx_omnigent.git_guard.finder import (
    first_git_write,
    first_git_write_by_pattern,
)

#: The exit code for a request the hook cannot read. Claude Code shows
#: the message and runs the command as usual: an unreadable request is
#: Claude Code's bug, not the agent's.
UNREADABLE = 1

#: What the hook names when it cannot parse a command that mentions git.
UNPARSED = 'git (the hook could not parse this command)'

GIT_WORD = re.compile(r'\bgit\b')

Finder = Callable[[str], str | None]


def reason(invocation: str) -> str:
    """
    The refusal the agent reads.

    :param invocation: The git invocation that writes.
    :returns: What to do instead.
    """
    return (
        f'Blocked by the git-write hook: `{invocation}` changes git '
        'state. The user runs every git operation that changes '
        'repository state -- hand them the command instead. To toggle '
        'code temporarily, copy files to the scratchpad. Read-only git '
        '(status, diff, log, show, blame, ...) is allowed, and so are '
        'a plain `git fetch` and `git pull --ff-only`.'
    )


def decision(invocation: str) -> dict[str, dict[str, str]]:
    """
    Claude Code's ``deny`` decision for a git write.

    :param invocation: The git invocation that writes.
    :returns: The JSON object to print.
    """
    return {
        'hookSpecificOutput': {
            'hookEventName': 'PreToolUse',
            'permissionDecision': 'deny',
            'permissionDecisionReason': reason(invocation),
        }
    }


def find_write(
    command: str,
    stderr: TextIO,
    find: Finder = first_git_write,
    fallback: Finder = first_git_write_by_pattern,
) -> str | None:
    """
    The git write in ``command``, refusing when the hook itself fails.

    A bug in the parser must not let git through, so when it fails the
    cruder pattern decides, and when that fails too any command that
    mentions git is refused.

    :param command: The Bash command line.
    :param stderr: Where a failure is reported.
    :param find: The parser.
    :param fallback: The pattern search.
    :returns: The invocation to refuse, or None.
    """
    for search in (find, fallback):
        try:
            return search(command)
        except Exception as error:
            print(f'block_git_writes: {error!r}', file=stderr)
    return UNPARSED if GIT_WORD.search(command) else None


def read_command(stdin: TextIO) -> object:
    """
    The Bash command in Claude Code's request.

    :param stdin: The request, as JSON.
    :returns: The ``tool_input.command`` value, whatever its type.
    :raises ValueError: When the request is not JSON.
    :raises KeyError: When the request has no command.
    :raises TypeError: When the request is not an object.
    """
    payload = json.load(stdin)
    return payload['tool_input']['command']


def main(stdin: TextIO, stdout: TextIO, stderr: TextIO) -> int:
    """
    Answer one PreToolUse request.

    :param stdin: Claude Code's request.
    :param stdout: Where a ``deny`` decision goes.
    :param stderr: Where problems are reported.
    :returns: 0, or :data:`UNREADABLE` for a request it cannot read.
    """
    try:
        command = read_command(stdin)
    except (ValueError, KeyError, TypeError) as error:
        print(
            f'block_git_writes: unreadable hook input: {error}',
            file=stderr,
        )
        return UNREADABLE
    if not isinstance(command, str):
        return 0
    found = find_write(command, stderr)
    if found is not None:
        json.dump(decision(found), stdout)
    return 0
