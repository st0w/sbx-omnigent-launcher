"""
Whether one git invocation, already split into words, changes state.

An allowlist: a subcommand passes only when it is known to read, or
when its arguments select a read-only form. Anything else, an unknown
subcommand or an alias among them, counts as a write.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence

from sbx_omnigent.git_guard import fetch_pull, subcommands

READ_ONLY_SUBCOMMANDS = frozenset({
    'annotate', 'blame', 'cat-file', 'check-attr', 'check-ignore',
    'cherry', 'count-objects', 'describe', 'diff', 'for-each-ref',
    'grep', 'help', 'log', 'ls-files', 'ls-remote', 'ls-tree',
    'merge-base', 'name-rev', 'range-diff', 'rev-list', 'rev-parse',
    'shortlog', 'show', 'show-branch', 'show-ref', 'status', 'var',
    'verify-commit', 'verify-tag', 'version', 'whatchanged',
})

#: Options git itself takes before the subcommand, given a separate
#: value.
GLOBAL_OPTIONS_WITH_VALUE = frozenset({
    '-C', '-c', '--git-dir', '--work-tree', '--namespace',
    '--config-env', '--super-prefix',
})

CONDITIONAL_SUBCOMMANDS: Mapping[str, Callable[[Sequence[str]], bool]] = {
    'branch': subcommands.branch_is_read_only,
    'config': subcommands.config_is_read_only,
    'fetch': fetch_pull.fetch_is_read_only,
    'notes': subcommands.notes_is_read_only,
    'pull': fetch_pull.pull_is_read_only,
    'reflog': subcommands.reflog_is_read_only,
    'remote': subcommands.remote_is_read_only,
    'stash': subcommands.stash_is_read_only,
    'submodule': subcommands.submodule_is_read_only,
    'tag': subcommands.tag_is_read_only,
    'worktree': subcommands.worktree_is_read_only,
}


def git_is_read_only(args: Sequence[str]) -> bool:
    """
    Whether ``git <args>`` leaves repository state unchanged.

    :param args: The words after ``git``, global options included.
    :returns: True for a read, or for no subcommand at all (``git``,
        ``git --version``, ``git -C dir``), which runs nothing.
    """
    i = 0
    while i < len(args) and args[i].startswith('-'):
        if args[i] in GLOBAL_OPTIONS_WITH_VALUE:
            i += 1
        i += 1
    if i >= len(args):
        return True
    subcommand, rest = args[i], args[i + 1:]
    if subcommand in READ_ONLY_SUBCOMMANDS:
        return True
    check = CONDITIONAL_SUBCOMMANDS.get(subcommand)
    return check is not None and check(rest)
