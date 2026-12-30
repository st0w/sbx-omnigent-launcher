"""
What an agent's clone keeps out of its commits.

Every clone an agent writes in has a local exclude list
(``.git/info/exclude``), which git reads like a ``.gitignore`` but
which is never committed, so nothing it hides reaches the repository's
own ignore rules. The runner commits a writer's work with
``git add -A``, and its settle-wait and late-write check read
``git status``: a file the list hides is neither committed nor read as
the agent's work.

It hides three kinds of file: the runner's own helper files (see
:func:`write_ignored`), the scratch folder a failed git probe leaves,
and what a write cut off half-way leaves (see
:data:`LEFTOVER_WRITE_EXCLUDE`).
"""

from __future__ import annotations

import os
from collections.abc import Callable

import click

#: The folder ``git update-index --test-untracked-cache`` leaves behind
#: when its test fails, excluded in every clone an agent writes in.
#: Omnigent's runner runs that test in the agent's repository, and on an
#: sbx mount it fails: editing a file changes its folder's timestamp,
#: which git's test does not allow. Git then leaves its scratch folder
#: (``newfile``, ``new-dir/new``) at the top of the repository, where a
#: ``git add -A`` committed it into a writer's branch and a tests-only
#: stage was failed for it. Anchored to the top, where git makes it.
GIT_PROBE_EXCLUDE = '/mtime-test-*/'

#: What a write that saves to a temporary file, then renames it into
#: place, leaves when it is cut off between the two:
#: ``<name>.tmp.<pid>.<...>``, at any depth. Seen live (gcp-keys-2,
#: 2026-12-20): a host power cycle stopped a writer's VM mid-write, a
#: resume committed the worktree, and
#: ``key_status_number_bounds_test.rs.tmp.342.*`` went into the
#: writer's branch, while the change it carried never reached the test
#: file and nothing said so. A digit must follow ``.tmp.``, so
#: ``notes.tmp.txt`` is still committed; a tracked file is never
#: hidden by an exclude list.
LEFTOVER_WRITE_EXCLUDE = '*.tmp.[0-9]*'

#: Every pattern a clone an agent writes in excludes.
CLONE_EXCLUDES = (GIT_PROBE_EXCLUDE, LEFTOVER_WRITE_EXCLUDE)

_TMP = '.tmp.'


def exclude(clone: str, pattern: str) -> None:
    """
    Add *pattern* to a clone's ``.git/info/exclude``, once.

    :param clone: The clone directory.
    :param pattern: One gitignore pattern.
    """
    path = os.path.join(clone, '.git', 'info', 'exclude')
    os.makedirs(os.path.dirname(path), exist_ok=True)
    existing = ''
    if os.path.exists(path):
        with open(path, encoding='utf-8') as fh:
            existing = fh.read()
    if pattern not in existing.split():
        with open(path, 'a', encoding='utf-8') as fh:
            if existing and not existing.endswith('\n'):
                fh.write('\n')
            fh.write(f'{pattern}\n')


def exclude_leftovers(clone: str) -> None:
    """
    Hide from *clone*'s commits what agents' tools leave behind.

    Called when a clone is made, and again before each commit of a
    node's work, so a clone made before a pattern was added gets it.

    :param clone: The clone directory.
    """
    for pattern in CLONE_EXCLUDES:
        exclude(clone, pattern)


def write_ignored(clone: str, name: str, content: str) -> None:
    """
    Write ``name`` into a clone and hide it from git there.

    Used to hand an agent a large turn as a file it reads instead of an
    over-long paste (see ``SessionDriver.drive``). Hidden so it is
    (a) never staged by a commit's ``git add -A`` and (b) never shown
    by the settle-wait's ``git status --porcelain``: a helper file git
    could see would falsely satisfy the settle before the agent has
    written anything. The exclude entry is written BEFORE the file, so
    it is hidden the instant it exists.

    :param clone: The node's clone directory (the agent's mounted
        working directory).
    :param name: Filename to write at the clone's top; a bare filename
        with no path separators.
    :param content: File contents.
    :raises click.ClickException: If *name* is not a bare filename.
    """
    if '/' in name or name in ('', '.', '..'):
        raise click.ClickException(
            f'ignored-file name must be a bare filename: {name!r}'
        )
    exclude(clone, name)
    with open(os.path.join(clone, name), 'w', encoding='utf-8') as fh:
        fh.write(content)


def leftover_writes(
    run: Callable[[list[str]], str], clone: str
) -> list[str]:
    """
    The files a write cut off half-way left in *clone*.

    :param run: Runs a git command and returns its output.
    :param clone: The clone directory.
    :returns: Their paths from the clone's top, sorted; tracked files
        are not among them.
    """
    out = run([
        'git', '-C', clone, 'ls-files', '--others', '--ignored',
        f'--exclude={LEFTOVER_WRITE_EXCLUDE}', '-z',
    ])
    return sorted(rel for rel in out.split('\0') if rel)


def leftover_line(node_id: str, rel: str) -> str:
    """
    Say that a commit of *node_id*'s work held back the leftover *rel*.

    The file it was for may lack the change the write carried, so the
    line names it too.

    :param node_id: The node whose work was committed.
    :param rel: The leftover's path from the clone's top.
    :returns: One log line.
    """
    target = rel[: rel.rindex(_TMP)] if _TMP in rel else rel
    return (
        f'[commit] {node_id}: left out {rel}: a write that never '
        f'finished; {target} may lack that change.'
    )
