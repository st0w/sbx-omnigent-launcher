"""
Which forms of the git subcommands that both read and write only read.

``git branch`` lists branches or makes one, ``git config`` reads a key
or sets it, and so on. Each check here says whether its subcommand's
arguments select a read-only form. Anything it does not recognise
counts as a write, since the hook allows only what it knows is safe.
Fetch and pull have checks of their own, in
:mod:`sbx_omnigent.git_guard.fetch_pull`.
"""

from __future__ import annotations

from collections.abc import Sequence

from sbx_omnigent.git_guard.flags import (
    long_flag_names,
    positionals,
    short_flag_letters,
)

#: Options of ``git branch`` and ``git tag`` that filter or format a
#: listing, with a separate value that is not a name to create.
LISTING_VALUE_FLAGS = frozenset({
    '--contains', '--no-contains', '--merged', '--no-merged',
    '--points-at', '--sort', '--format', '--column',
})

BRANCH_WRITE_LONG = frozenset({
    '--delete', '--move', '--copy', '--force', '--set-upstream',
    '--set-upstream-to', '--unset-upstream', '--edit-description',
    '--track', '--no-track', '--create-reflog',
})
BRANCH_WRITE_SHORT = frozenset('dDmMcCfut')

TAG_WRITE_LONG = frozenset({
    '--delete', '--annotate', '--sign', '--local-user', '--force',
    '--message', '--file', '--edit',
})
TAG_WRITE_SHORT = frozenset('dasufmFe')

CONFIG_WRITE_LONG = frozenset({
    '--unset', '--unset-all', '--add', '--replace-all', '--edit',
    '--rename-section', '--remove-section',
})
CONFIG_READ_LONG = frozenset({
    '--get', '--get-all', '--get-regexp', '--get-urlmatch', '--list',
    '--get-color', '--get-colorbool',
})
CONFIG_VALUE_FLAGS = frozenset({
    '--file', '-f', '--blob', '--type', '--default', '--comment',
})
#: ``git config`` subcommands, the form newer git prefers.
CONFIG_WRITE_ACTIONS = frozenset({
    'set', 'unset', 'rename-section', 'remove-section', 'edit',
})
CONFIG_READ_ACTIONS = frozenset({'get', 'list'})

REFLOG_WRITE_ACTIONS = frozenset({'expire', 'delete', 'drop', 'write'})


def _lists_names(
    args: Sequence[str],
    write_long: frozenset[str],
    write_short: frozenset[str],
) -> bool:
    """
    Whether ``git branch`` or ``git tag`` only lists.

    Either lists when it is asked to (``--list`` or ``-l``) or names
    nothing to create, once every flag that writes is ruled out.

    :param args: The arguments after the subcommand.
    :param write_long: Its long flags that write.
    :param write_short: Its short flag letters that write.
    :returns: True when the command only lists.
    """
    letters = short_flag_letters(args)
    if long_flag_names(args) & write_long or letters & write_short:
        return False
    if '--list' in args or 'l' in letters:
        return True
    return not positionals(args, LISTING_VALUE_FLAGS)


def branch_is_read_only(args: Sequence[str]) -> bool:
    """
    Whether ``git branch <args>`` only lists or shows branches.

    :param args: The arguments after ``branch``.
    :returns: True for a listing such as ``--show-current``.
    """
    return _lists_names(args, BRANCH_WRITE_LONG, BRANCH_WRITE_SHORT)


def tag_is_read_only(args: Sequence[str]) -> bool:
    """
    Whether ``git tag <args>`` only lists tags.

    :param args: The arguments after ``tag``.
    :returns: True for a listing.
    """
    return _lists_names(args, TAG_WRITE_LONG, TAG_WRITE_SHORT)


def stash_is_read_only(args: Sequence[str]) -> bool:
    """
    Whether ``git stash <args>`` only lists or shows.

    :param args: The arguments after ``stash``.
    :returns: False for a bare ``git stash``, which is ``stash push``.
    """
    return bool(args) and args[0] in {'list', 'show'}


def remote_is_read_only(args: Sequence[str]) -> bool:
    """
    Whether ``git remote <args>`` only lists or shows remotes.

    :param args: The arguments after ``remote``.
    :returns: True for a listing, ``show`` or ``get-url``.
    """
    rest = [arg for arg in args if arg not in {'-v', '--verbose'}]
    return not rest or rest[0] in {'show', 'get-url'}


def config_is_read_only(args: Sequence[str]) -> bool:
    """
    Whether ``git config <args>`` only reads.

    :param args: The arguments after ``config``.
    :returns: True for a read: ``--get``, ``get``, ``--list``, ``-l``
        or one bare key. A key and a value set it.
    """
    if long_flag_names(args) & CONFIG_WRITE_LONG:
        return False
    if 'e' in short_flag_letters(args):
        return False
    found = positionals(args, CONFIG_VALUE_FLAGS)
    if found and found[0] in CONFIG_WRITE_ACTIONS:
        return False
    if found and found[0] in CONFIG_READ_ACTIONS:
        return True
    if long_flag_names(args) & CONFIG_READ_LONG or '-l' in args:
        return True
    return len(found) == 1


def reflog_is_read_only(args: Sequence[str]) -> bool:
    """
    Whether ``git reflog <args>`` only shows the reflog.

    :param args: The arguments after ``reflog``.
    :returns: False for ``expire``, ``delete``, ``drop`` and ``write``.
    """
    found = positionals(args, frozenset())
    return not found or found[0] not in REFLOG_WRITE_ACTIONS


def worktree_is_read_only(args: Sequence[str]) -> bool:
    """
    Whether ``git worktree <args>`` only lists worktrees.

    :param args: The arguments after ``worktree``.
    :returns: True for ``list`` alone.
    """
    return bool(args) and args[0] == 'list'


def submodule_is_read_only(args: Sequence[str]) -> bool:
    """
    Whether ``git submodule <args>`` only reports.

    :param args: The arguments after ``submodule``.
    :returns: True for a bare call, ``status`` or ``summary``.
    """
    return not args or args[0] in {'status', 'summary'}


def notes_is_read_only(args: Sequence[str]) -> bool:
    """
    Whether ``git notes <args>`` only lists or shows notes.

    :param args: The arguments after ``notes``.
    :returns: True for a bare call, ``list`` or ``show``.
    """
    return not args or args[0] in {'list', 'show'}
