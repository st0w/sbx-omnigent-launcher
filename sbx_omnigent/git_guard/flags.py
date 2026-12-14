"""
Reading a git command's arguments: its flags and its positionals.

Short flags may be bundled (``-vD`` is ``-v -D``) and long flags may
carry a value after ``=``, so each check here looks past both.
"""

from __future__ import annotations

from collections.abc import Sequence, Set


def positionals(args: Sequence[str], value_flags: Set[str]) -> list[str]:
    """
    The arguments that are not flags.

    A flag in ``value_flags`` given as its own token takes the next
    token as its value, so that value is skipped too. Everything after
    ``--`` counts, and so does a lone ``-``.

    :param args: The arguments after the subcommand.
    :param value_flags: Flags that take a separate value.
    :returns: The positional arguments, in order.
    """
    found: list[str] = []
    skip_next = False
    after_double_dash = False
    for arg in args:
        if skip_next:
            skip_next = False
        elif after_double_dash:
            found.append(arg)
        elif arg == '--':
            after_double_dash = True
        elif arg.startswith('-') and arg != '-':
            skip_next = arg in value_flags
        else:
            found.append(arg)
    return found


def short_flag_letters(args: Sequence[str]) -> set[str]:
    """
    Every letter given in a single-dash flag.

    :param args: The arguments after the subcommand.
    :returns: The letters, so ``-vD`` reads as ``v`` and ``D``.
    """
    letters: set[str] = set()
    for arg in args:
        if arg.startswith('-') and not arg.startswith('--') and len(arg) > 1:
            letters.update(arg[1:])
    return letters


def long_flag_names(args: Sequence[str]) -> set[str]:
    """
    Every double-dash flag, without any ``=value``.

    :param args: The arguments after the subcommand.
    :returns: The flag names, such as ``--delete``.
    """
    return {arg.split('=', 1)[0] for arg in args if arg.startswith('--')}
