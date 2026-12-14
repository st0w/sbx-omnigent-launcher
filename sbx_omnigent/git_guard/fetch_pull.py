"""
The two forms of fetch and pull that only bring a clone up to date.

A plain ``git fetch`` writes only remote-tracking refs and tags, and
``git pull --ff-only`` only fast-forwards, never making a merge commit.
Both are allowed, which is safe only where the agent's GitHub token is
read-only: nothing fetched with it can be pushed back. Every option
that would do more is refused, and so is a refspec naming a local ref.
"""

from __future__ import annotations

from collections.abc import Sequence, Set

from sbx_omnigent.git_guard.flags import (
    long_flag_names,
    positionals,
    short_flag_letters,
)

#: Fetch options with a separate value, so that value is not taken for
#: a repository or a refspec.
FETCH_VALUE_FLAGS = frozenset({
    '--depth', '--deepen', '--shallow-since', '--shallow-exclude', '-j',
    '--jobs', '-o', '--server-option', '--upload-pack',
    '--negotiation-tip', '--refmap', '--filter',
    '--recurse-submodules-default', '--submodule-prefix',
})
PULL_VALUE_FLAGS = FETCH_VALUE_FLAGS | {
    '-s', '--strategy', '-X', '--strategy-option',
}

#: Fetch options that change more than remote-tracking refs and tags:
#: ``--refmap`` and ``--update-head-ok`` can write local branches,
#: ``--prune-tags`` deletes local tags, ``--set-upstream`` writes
#: config, and ``--upload-pack`` runs a command of the caller's choice.
FETCH_WRITE_LONG = frozenset({
    '--refmap', '--update-head-ok', '--prune-tags', '--set-upstream',
    '--upload-pack',
})
FETCH_WRITE_SHORT = frozenset('uP')

#: Pull options that could do more than fast-forward: rebase, merge
#: commits, squash, or stash and re-apply local changes.
PULL_WRITE_LONG = FETCH_WRITE_LONG | {
    '--rebase', '--no-ff', '--ff', '--squash', '--autostash', '--commit',
}
PULL_WRITE_SHORT = FETCH_WRITE_SHORT | {'r'}


def refspecs_name_no_destination(
    args: Sequence[str], value_flags: Set[str]
) -> bool:
    """
    Whether every refspec after the repository leaves out ``:dst``.

    The first positional is the repository, which may be a URL with a
    colon; a colon in any later one names a local ref to write.

    :param args: The arguments after ``fetch`` or ``pull``.
    :param value_flags: Its flags that take a separate value.
    :returns: True when no refspec names a destination.
    """
    refspecs = positionals(args, value_flags)[1:]
    return not any(':' in refspec for refspec in refspecs)


def _writes(
    args: Sequence[str], write_long: Set[str], write_short: Set[str]
) -> bool:
    """
    Whether any of ``args`` is a flag that writes.

    :param args: The arguments after the subcommand.
    :param write_long: The long flags that write.
    :param write_short: The short flag letters that write.
    :returns: True when one is given.
    """
    return bool(
        long_flag_names(args) & write_long
        or short_flag_letters(args) & write_short
    )


def fetch_is_read_only(args: Sequence[str]) -> bool:
    """
    Whether ``git fetch <args>`` writes only remote-tracking refs.

    :param args: The arguments after ``fetch``.
    :returns: True for a plain fetch.
    """
    if _writes(args, FETCH_WRITE_LONG, FETCH_WRITE_SHORT):
        return False
    return refspecs_name_no_destination(args, FETCH_VALUE_FLAGS)


def pull_is_read_only(args: Sequence[str]) -> bool:
    """
    Whether ``git pull <args>`` can only fast-forward.

    :param args: The arguments after ``pull``.
    :returns: True only with ``--ff-only`` and nothing that writes more.
    """
    if '--ff-only' not in args:
        return False
    if _writes(args, PULL_WRITE_LONG, PULL_WRITE_SHORT):
        return False
    return refspecs_name_no_destination(args, PULL_VALUE_FLAGS)
