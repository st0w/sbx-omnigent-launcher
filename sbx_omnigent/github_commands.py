"""
The ``gh`` commands a publish runs, and what it reads back from them.

The pull request ``gh pr create`` opens, and the slug every ``gh -R``
names, are read from GitHub URLs here.
"""

from __future__ import annotations

import re

import click

from sbx_omnigent.github_mentions import neutralize_mentions


def pr_number(pr_url: str, slug: str) -> int | None:
    """
    The number of a pull request on *slug*, from its URL.

    :param pr_url: A URL as ``gh pr create`` prints it.
    :param slug: ``owner/repo`` the PR must belong to.
    :returns: The number, or ``None`` for anything else.
    """
    match = re.fullmatch(
        rf'https://github\.com/{re.escape(slug)}/pull/(\d+)/?',
        pr_url.strip(),
    )
    return int(match.group(1)) if match else None


def github_slug(repo_url: str) -> str:
    """
    Extract ``owner/repo`` from a GitHub URL for ``gh -R``.

    Also the validator for "can this target open a PR at all?" — the
    runner calls it at startup so ``publish: mode: pr`` against a
    non-GitHub target (a local path, say) fails in seconds instead of
    at the end of the first build.

    :param repo_url: An ``https://`` / ``ssh://`` / ``git@`` GitHub URL.
    :returns: ``"owner/repo"``.
    :raises click.ClickException: If owner/repo cannot be parsed.
    """
    url = repo_url
    if url.startswith('git@'):
        _host, _sep, path = url.partition(':')
    elif '://' in url:
        after = url.split('://', 1)[1]
        path = after.split('/', 1)[1] if '/' in after else ''
    else:
        raise click.ClickException(
            f'cannot parse a GitHub slug from {repo_url!r}'
        )
    path = path.strip('/')
    if path.endswith('.git'):
        path = path[:-4]
    parts = [p for p in path.split('/') if p]
    if len(parts) < 2:
        raise click.ClickException(
            f'cannot parse owner/repo from {repo_url!r}'
        )
    return f'{parts[-2]}/{parts[-1]}'


def pr_create_command(
    slug: str,
    *,
    head: str,
    base: str,
    title: str,
    body: str,
    draft: bool,
) -> list[str]:
    """
    Build the ``gh pr create`` argv (a draft PR by default).

    :param slug: ``owner/repo`` for ``-R``.
    :param head: The task branch to open the PR from.
    :param base: The base branch to merge into.
    :param title: PR title.
    :param body: PR body.
    :param draft: Open as a draft (the human marks it ready).
    :returns: The ``gh`` argv.
    """
    cmd = [
        'gh',
        'pr',
        'create',
        '-R',
        slug,
        '--base',
        base,
        '--head',
        head,
        '--title',
        neutralize_mentions(title),
        '--body',
        neutralize_mentions(body),
    ]
    if draft:
        cmd.append('--draft')
    return cmd
