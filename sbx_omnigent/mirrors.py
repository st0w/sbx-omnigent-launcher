"""
The canonical mirror of a repository: cloned once, fetched after.

Every run is cut from a bare mirror of its ``repo:``. A repository on
GitHub is cloned and fetched with the publish token, as the pushes
are, never with whatever credentials the host's git offers: the
host's helper may hold a broad personal token, and a run must read
what its own identity can read. Any other ``repo:`` (a local path, an
ssh remote) is fetched as before.

A local ``repo:`` is cloned ``--no-local``, through git's own
transport, as every later fetch is. A plain local clone copies the
source's ``.git`` instead, and git refuses one owned by another user,
as a project's checkout is for a runner of its own user. The fix git
suggests, ``safe.directory``, would let that checkout's config run
commands as the runner, who holds the publish token; the transport
(``upload-pack``) avoids the source's config and hooks. For a URL the
flag changes nothing.
"""

from __future__ import annotations

import hashlib
import os
import re
import urllib.parse
from collections.abc import Callable

import click

from sbx_omnigent.safe_names import validate_name

#: Runs a git command and returns its output.
Git = Callable[[list[str]], str]

#: Git's own rule: ``host:path`` with no ``/`` before the colon is an
#: scp-style remote, not a local path.
_SCP_LIKE_RE = re.compile(r'[^/]+:')


def on_github(repo_url: str) -> bool:
    """
    Whether *repo_url* is fetched over https from GitHub.

    :param repo_url: A remote URL or a local path.
    :returns: ``True`` for ``https://github.com/...``.
    """
    return repo_url.startswith('https://github.com/')


def repo_identity(repo_url: str) -> str:
    """
    What makes two spellings of ``repo:`` the same repository.

    :param repo_url: A remote URL or a local path.
    :returns: A remote without its trailing ``/`` or ``.git``, or a
        local path resolved with :func:`os.path.realpath`.
    """
    if '://' in repo_url or _SCP_LIKE_RE.match(repo_url):
        remote = repo_url.rstrip('/')
        return remote[:-4] if remote.endswith('.git') else remote
    return os.path.realpath(repo_url)


def repo_name(repo_url: str) -> str:
    """
    Derive the canonical mirror's base name from a repo URL.

    :param repo_url: e.g. ``"https://github.com/org/repo.git"`` or
        ``"git@github.com:org/repo"``.
    :returns: The last path segment with ``.git`` stripped, e.g.
        ``"repo"``.
    :raises click.ClickException: If no safe name can be derived.
    """
    last = repo_url.rstrip('/').split('/')[-1]
    if ':' in last:
        last = last.rsplit(':', 1)[-1]
    name = last[:-4] if last.endswith('.git') else last
    return validate_name(name, 'repo name')


def repo_key(repo_url: str) -> str:
    """
    Name a repository's mirror and build cache under the canonical root.

    The name alone is not enough: ``org-a/app`` and ``org-b/app`` both
    give ``app``, and keyed by it a run for one was cut from the
    other's mirror and published that history to the repository it
    was meant for. So a short hash of the whole repository follows the
    readable name.

    :param repo_url: A remote URL or a local path.
    :returns: ``<name>-<12 hex>``, e.g. ``"app-3f2a9c1b0d4e"``.
    :raises click.ClickException: If no safe name can be derived.
    """
    identity = repo_identity(repo_url)
    digest = hashlib.sha256(identity.encode('utf-8')).hexdigest()[:12]
    return f'{repo_name(identity)}-{digest}'


def display_url(url: str) -> str:
    """
    *url* safe to print: any userinfo (a token, say) masked.

    :param url: A remote URL or a local path.
    :returns: *url* with ``user[:pass]@`` replaced by ``***@``.
    """
    if '://' not in url:
        return url
    parts = urllib.parse.urlsplit(url)
    if '@' not in parts.netloc:
        return url
    host = parts.netloc.rsplit('@', 1)[1]
    return urllib.parse.urlunsplit(parts._replace(netloc=f'***@{host}'))


def ensure_mirror(
    path: str, repo_url: str, *, local: Git, remote: Git
) -> None:
    """
    Clone the bare mirror of *repo_url* at *path*, or fetch it.

    The mirror is fetch-only (never pushed to), so refreshing it can't
    drop a task branch.

    :param path: Where the mirror is.
    :param repo_url: The repository it mirrors.
    :param local: Runs git commands that read only the mirror.
    :param remote: Runs the git commands that reach *repo_url*: with
        the publish token for a repository on GitHub.
    :raises click.ClickException: If the mirror is another
        repository's, or a git command fails.
    """
    if os.path.isdir(path):
        _check_origin(path, repo_url, local)
        remote(['git', '-C', path, 'fetch', '--prune', 'origin'])
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    remote(['git', 'clone', '--mirror', '--no-local', repo_url, path])


def _check_origin(path: str, repo_url: str, local: Git) -> None:
    """
    Refuse a mirror that is not a mirror of *repo_url*.

    The key makes a collision unlikely; this makes one loud. A run cut
    from the wrong mirror works on another repository's code and
    publishes its history to *repo_url*.

    :param path: The existing mirror.
    :param repo_url: The repository the run is for.
    :param local: Runs a git command that reads only the mirror.
    :raises click.ClickException: If the mirror's origin is unreadable
        or names another repository.
    """
    try:
        origin = local(
            ['git', '-C', path, 'config', '--get', 'remote.origin.url']
        ).strip()
    except click.ClickException as exc:
        raise click.ClickException(
            f'cannot read the origin of the mirror at {path}: '
            f'{exc.message}'
        ) from exc
    if repo_identity(origin) != repo_identity(repo_url):
        raise click.ClickException(
            f'the mirror at {path} is a mirror of '
            f'{display_url(origin)!r}, not {display_url(repo_url)!r}. '
            f'Refusing to fetch it: a run cut from it would work on the '
            f'wrong repository and could publish that history to yours. '
            f'Move it aside and the next run clones a fresh mirror.'
        )
