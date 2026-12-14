"""
Finding a git command that writes, anywhere in a shell command line.

Git is found in any command position: after ``;``, ``&&``, ``||``,
``|``, ``&``, a newline, ``(``, ``$(...)``, a backtick, ``then``,
``do`` or ``else``, and after prefixes such as ``env``, ``sudo``,
``xargs``, ``time``, ``timeout``, ``nice`` and ``find -exec``. The
script of ``sh -c`` and the arguments of ``eval`` are read too. Git
run from inside another interpreter
(``python -c "subprocess.run(['git', ...])"``), or from a heredoc fed
to a shell, is not found.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterator, Sequence

from sbx_omnigent.git_guard.classify import git_is_read_only
from sbx_omnigent.git_guard.shell_words import (
    is_operator,
    is_redirection,
    prepare,
    tokenize,
    words_until_operator,
)

ASSIGNMENT = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*=')
NUMBER_OR_DURATION = re.compile(r'^\d+(\.\d+)?[smhd]?$')

#: Words after which the next word is still in command position.
KEYWORDS = frozenset({
    'then', 'do', 'else', 'elif', 'if', 'while', 'until', '!', '{',
})
#: Commands that run the command after their own flags.
RUNNERS = frozenset({
    'builtin', 'caffeinate', 'command', 'exec', 'ionice', 'nice',
    'nohup', 'stdbuf', 'time', 'timeout', 'watch',
})
#: Runners' flags that take a separate value. These runners count as
#: runners too.
RUNNER_VALUE_FLAGS: dict[str, frozenset[str]] = {
    'env': frozenset({
        '-u', '--unset', '-C', '--chdir', '-S', '--split-string',
    }),
    'nice': frozenset({'-n', '--adjustment'}),
    'sudo': frozenset({
        '-u', '--user', '-g', '--group', '-C', '-D', '-h', '-p', '-U',
        '-r', '-t', '-T',
    }),
    'timeout': frozenset({'-s', '--signal', '-k', '--kill-after'}),
    'xargs': frozenset({
        '-a', '-d', '-E', '-I', '-L', '-n', '-P', '-s', '--arg-file',
        '--delimiter', '--max-args', '--max-procs', '--replace',
    }),
}
SHELLS = frozenset({'bash', 'dash', 'ksh', 'sh', 'zsh'})
FIND_EXEC = frozenset({'-exec', '-execdir', '-ok', '-okdir'})
#: How deep ``sh -c`` and ``eval`` nest before the hook stops reading.
MAX_DEPTH = 4

#: The fallback's view of a git call: ``git`` as a word, then its
#: arguments up to the next separator.
GIT_CALL = re.compile(
    r'(?:^|[\s;&|(){}`])(?:\S*/)?git(?=\s|$)([^;&|()\n`]*)'
)


def skip_runner_options(tokens: Sequence[str], i: int, runner: str) -> int:
    """
    The index past a runner's own flags, assignments and numbers.

    :param tokens: Every token of the command line.
    :param i: The index after the runner's name.
    :param runner: The runner's name, such as ``sudo``.
    :returns: The index of the command the runner runs.
    """
    value_flags = RUNNER_VALUE_FLAGS.get(runner, frozenset())
    while i < len(tokens) and not is_operator(tokens[i]):
        token = tokens[i]
        if token in value_flags:
            i += 2
        elif (
            token.startswith('-')
            or ASSIGNMENT.match(token)
            or NUMBER_OR_DURATION.match(token)
        ):
            i += 1
        else:
            break
    return i


def _past_prefix(tokens: Sequence[str], i: int) -> int:
    """
    The index past a word that leaves the next in command position.

    :param tokens: Every token of the command line.
    :param i: The index of a word in command position.
    :returns: The index after an assignment, a keyword or a runner and
        its options; ``i`` itself when the word is a command.
    """
    token = tokens[i]
    if ASSIGNMENT.match(token) or token in KEYWORDS:
        return i + 1
    name = os.path.basename(token)
    if name in RUNNERS or name in RUNNER_VALUE_FLAGS:
        return skip_runner_options(tokens, i + 1, name)
    return i


def command_starts(tokens: Sequence[str]) -> Iterator[int]:
    """
    The index of every command's name.

    :param tokens: Every token of the command line.
    :returns: An iterator over the indexes, in order.
    """
    i = 0
    at_command = True
    while i < len(tokens):
        token = tokens[i]
        if is_redirection(token):
            i += 2
        elif is_operator(token) or token in FIND_EXEC:
            at_command = True
            i += 1
        elif not at_command:
            i += 1
        elif (after := _past_prefix(tokens, i)) != i:
            i = after
        else:
            yield i
            at_command = False
            i += 1


def shell_script_argument(words: Sequence[str]) -> str | None:
    """
    The script passed to ``sh -c SCRIPT``, also ``-lc``, ``-ec`` ...

    :param words: The shell's arguments.
    :returns: The script, or None when there is no ``-c``.
    """
    for index, word in enumerate(words):
        if word.startswith('-') and not word.startswith('--'):
            if 'c' in word[1:]:
                return words[index + 1] if index + 1 < len(words) else None
    return None


def _write_in_command(
    name: str, words: Sequence[str], depth: int
) -> str | None:
    """
    The git write one command makes, itself or through a script.

    :param name: The command's name, possibly a path.
    :param words: Its arguments.
    :param depth: How deeply this command is nested.
    :returns: The git invocation that writes, or None.
    """
    program = os.path.basename(name)
    if program == 'git':
        if git_is_read_only(words):
            return None
        return ' '.join(['git', *words])
    if program == 'eval':
        return first_git_write(' '.join(words), depth + 1)
    if program in SHELLS:
        script = shell_script_argument(words)
        if script is not None:
            return first_git_write(script, depth + 1)
    return None


def first_git_write_in_tokens(
    tokens: Sequence[str], depth: int
) -> str | None:
    """
    The first git invocation that writes, among split tokens.

    :param tokens: Every token of the command line.
    :param depth: How deeply this command line is nested.
    :returns: The invocation, or None.
    """
    for start in command_starts(tokens):
        words = words_until_operator(tokens, start + 1)
        found = _write_in_command(tokens[start], words, depth)
        if found is not None:
            return found
    return None


def first_git_write_by_pattern(text: str) -> str | None:
    """
    The first git invocation that writes, found by pattern.

    The fallback for text the tokenizer rejects, such as an unbalanced
    quote. Cruder: every separator ends a command, quoted or not.

    :param text: The command line.
    :returns: The invocation, or None.
    """
    for match in GIT_CALL.finditer(text):
        words = match.group(1).split()
        if not git_is_read_only(words):
            return ' '.join(['git', *words])
    return None


def first_git_write(command: str, depth: int = 0) -> str | None:
    """
    The first invocation in ``command`` that changes git state.

    :param command: A Bash command line, as the agent wrote it.
    :param depth: How deeply this command line is nested in ``sh -c``
        or ``eval``; past :data:`MAX_DEPTH` it is not read.
    :returns: The invocation, or None when nothing writes.
    """
    if depth > MAX_DEPTH:
        return None
    text = prepare(command)
    try:
        tokens = tokenize(text)
    except ValueError:
        return first_git_write_by_pattern(text)
    return first_git_write_in_tokens(tokens, depth)
