"""
Bring the base branch's workflows onto a branch before it is pushed.

GitHub refuses a push that would create or update a file under
``.github/workflows/`` unless the pusher holds the ``workflows``
permission. The publishing App deliberately lacks it: with it, any
agent's branch could change CI. GitHub judges a NEW branch against the
base branch as it stands at push time, not against the commit the
branch started from. So when the base gains a workflow change while a
run is under way, every branch the run pushes carries the older
workflow files, and GitHub reads that as the run changing them. Live on
2026-12-27: Dependabot's github-actions bump was merged to ``main``
while a plan was being settled, and the plan's branch, whose only
commit added the plan, was refused.

Merging the base's current tip into the branch first makes its
workflows the base's own. A merge, not a copy of the files: it moves
the pull request's merge base to that tip, so the pull request still
shows only the run's changes. And only when the workflows differ: a
base that moved elsewhere is left alone, so no run takes on a merge,
or a conflict, that it does not need.
"""

from __future__ import annotations

from collections.abc import Callable

import click

#: Where GitHub keeps the files its ``workflows`` permission guards.
_WORKFLOWS = '.github/workflows'

#: Only a push to GitHub is judged this way.
_GITHUB = 'https://github.com/'

#: The merge's committer, as for the launcher's other commits.
_IDENTITY = ('pipeline-orchestrator', 'pipeline@localhost')

_WHY = (
    'The base changed files under .github/workflows/ after this run '
    'started. GitHub refuses a branch carrying older copies of them '
    'from an account without the workflows permission, which the '
    'publishing App does not hold, so the branch takes the base first.'
)


def bring_base_workflows(
    clone: str,
    branch: str,
    repo_url: str,
    base: str,
    *,
    run: Callable[[list[str]], str],
    run_publish: Callable[[list[str]], str],
    echo: Callable[[str], None] | None = None,
) -> bool:
    """
    Merge *base*'s tip into *branch* when their workflows differ.

    Best effort up to the merge: when GitHub cannot be read, the push
    goes ahead as it would have, and GitHub's own answer stands.

    :param clone: The node's clone, whose ``origin`` is the run's hub
        and whose checked-out branch is *branch*.
    :param branch: The node's branch, pushed to the hub after a merge.
    :param repo_url: The repository about to be pushed to.
    :param base: The base branch on *repo_url*.
    :param run: Runs a git command, returning its output.
    :param run_publish: Runs a git command as the publish identity.
    :param echo: Where the run's console lines go; ``None`` is
        :func:`click.echo`, looked up when called.
    :returns: Whether a merge was made and pushed to the hub.
    :raises click.ClickException: When the merge conflicts (nothing is
        pushed, and the clone is left with no merge under way), or
        git fails after the fetch.
    """
    if not repo_url.startswith(_GITHUB):
        return False
    say = echo or click.echo
    try:
        run_publish([
            'git', '-C', clone, 'fetch', '--quiet', repo_url,
            f'refs/heads/{base}',
        ])
    except click.ClickException as exc:
        say(
            f'[publish] could not read {base} from GitHub to compare its '
            f'workflows, so the branch is pushed as it is: '
            f'{exc.format_message()}'
        )
        return False
    tip = run(['git', '-C', clone, 'rev-parse', 'FETCH_HEAD']).strip()
    if _workflows(run, clone, 'HEAD') == _workflows(run, clone, tip):
        return False
    _merge(run, clone, base, tip)
    run(['git', '-C', clone, 'push', '--quiet', 'origin', branch])
    say(
        f'[publish] {base} on GitHub changed its workflows since this '
        f'run started; merged its tip {tip[:12]} into {branch}, so '
        f'GitHub accepts the push without the publishing App changing '
        f'workflows.'
    )
    return True


def _workflows(
    run: Callable[[list[str]], str], clone: str, rev: str
) -> str:
    """
    The workflows folder at *rev*, as git lists it.

    :param run: Runs a git command.
    :param clone: The repository.
    :param rev: The commit.
    :returns: Its tree entry (mode, id and path), or ``''`` when the
        commit has no such folder.
    """
    return run(['git', '-C', clone, 'ls-tree', rev, '--', _WORKFLOWS])


def _merge(
    run: Callable[[list[str]], str], clone: str, base: str, tip: str
) -> None:
    """
    Merge *tip* into the clone's branch, or leave it as it was.

    :param run: Runs a git command.
    :param clone: The node's clone.
    :param base: The base branch, for the messages.
    :param tip: The base's tip, already fetched.
    :raises click.ClickException: When the merge conflicts, naming the
        files, after the merge is undone; or when git fails otherwise.
    """
    name, email = _IDENTITY
    try:
        run([
            'git', '-C', clone,
            '-c', f'user.name={name}', '-c', f'user.email={email}',
            'merge', '--no-ff', '--no-edit',
            '-m', f'Merge {base} at {tip[:12]} before publishing',
            '-m', _WHY,
            tip,
        ])
    except click.ClickException:
        conflicted = run([
            'git', '-C', clone, 'diff', '--name-only', '--diff-filter=U',
        ]).split()
        if not conflicted:
            raise
        run(['git', '-C', clone, 'merge', '--abort'])
        raise click.ClickException(
            f'{base} on GitHub changed its workflows since this run '
            f'started, so the branch has to take {base} at {tip[:12]} '
            f'before GitHub accepts it, and that merge conflicts in: '
            f'{", ".join(conflicted)}. Nothing was pushed. Merge '
            f'{tip[:12]} into the branch in {clone}, commit it, and '
            f'resume the run.'
        ) from None
