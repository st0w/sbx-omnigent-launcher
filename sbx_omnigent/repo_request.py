"""
The two shapes Omnigent calls a launcher's ``start_host`` in.

Omnigent replaced ``start_host``'s ``repo_url`` / ``repo_branch`` /
``repo_name`` keywords with a single ``repos`` sequence. The launcher
accepts both, so one build serves releases on either side of that
change, and calls up into the installed base in whichever shape it
declares.
"""

from __future__ import annotations

import inspect
from typing import TYPE_CHECKING

import click
from omnigent.onboarding.sandboxes.base import ExecModelHostLauncher

from sbx_omnigent._compat import repo_workspace

if TYPE_CHECKING:
    from collections.abc import Sequence

    from sbx_omnigent._compat import RepoWorkspaceLike


def normalize_repo_request(
    repos: Sequence[RepoWorkspaceLike],
    repo_url: str | None,
    repo_branch: str | None,
    repo_name: str | None,
) -> tuple[str | None, str | None, str | None]:
    """
    Collapse either ``start_host`` call shape to one repository.

    Omnigent replaced ``start_host``'s ``repo_url`` / ``repo_branch``
    / ``repo_name`` keywords with a single ``repos`` sequence. Both
    are accepted so one launcher build serves either release; the
    rest of the launcher's ``start_host`` sees only the triple, and
    the mount sentinel is found through either shape.

    :param repos: The multi-repo sequence, empty when unused.
    :param repo_url: Legacy workspace — the mount sentinel, a clone
        URL, or ``None`` for an empty workspace.
    :param repo_branch: Legacy branch, or the sentinel's mode.
    :param repo_name: Legacy clone directory name.
    :returns: ``(url, branch, name)``, each ``None`` for an empty
        workspace.
    :raises click.ClickException: If both shapes are supplied at
        once, or if more than one repository is requested.
    """
    if repos and repo_url is not None:
        raise click.ClickException(
            'start_host takes either `repos` or `repo_url`, not both — '
            'this launcher accepts each shape so it can serve Omnigent '
            'releases on both sides of the multi-repo change, but a '
            'caller sending both leaves it no way to know which wins.'
        )
    if len(repos) > 1:
        # Refused, never truncated: this provider does not declare the
        # `multi_repo` capability, so the server rejects a multi-repo
        # request before it reaches here. A direct caller that gets
        # past that must hear about it — cloning the first repo and
        # dropping the rest hands the agent a workspace it cannot do
        # the job in, and nothing downstream would report why.
        raise click.ClickException(
            f'the sbx provider clones one repository per session, got '
            f'{len(repos)}. It does not declare the `multi_repo` '
            f'capability, so the server should never ask for more.'
        )
    if repos:
        only = repos[0]
        return only.url, only.branch, only.repo_name
    return repo_url, repo_branch, repo_name


def base_start_host_takes_repos() -> bool:
    """
    Whether the installed ``start_host`` takes ``repos=``.

    Omnigent replaced ``start_host``'s ``repo_url``/``repo_branch``/
    ``repo_name`` keywords with a single ``repos`` sequence, so a
    subclass that delegates upward must send the shape the INSTALLED
    base declares. Read off the signature rather than guessed from a
    version string: the signature is the thing that actually has to
    match, and probing it costs one introspection per VM launch.

    :returns: ``True`` for the multi-repo signature, ``False`` for
        the legacy per-field one.
    """
    parameters = inspect.signature(
        ExecModelHostLauncher.start_host
    ).parameters
    return 'repos' in parameters


def base_repo_kwargs(
    repos: Sequence[RepoWorkspaceLike],
    repo_url: str | None,
    repo_branch: str | None,
    repo_name: str | None,
) -> dict[str, object]:
    """
    Build the repository arguments the INSTALLED base class takes.

    The delegated (clone-in-VM) path calls up into Omnigent's own
    bootstrap, so it must pass the shape that Omnigent's
    ``start_host`` actually declares — which differs across the
    multi-repo change. Probed, not assumed: see
    :func:`base_start_host_takes_repos`.

    :param repos: The sequence as received, empty when the caller
        used the legacy keywords.
    :param repo_url: Normalized clone URL, or ``None``.
    :param repo_branch: Normalized branch, or ``None``.
    :param repo_name: Normalized clone directory name, or ``None``.
    :returns: Keyword arguments to splat into ``super().start_host``.
    """
    if not base_start_host_takes_repos():
        return {
            'repo_url': repo_url,
            'repo_branch': repo_branch,
            'repo_name': repo_name,
        }
    if repos:
        # Pass the caller's own records up untouched — the common
        # case on a current Omnigent, and nothing here improves them.
        return {'repos': repos}
    if repo_url is None:
        return {'repos': ()}
    # A legacy caller met a current base. Omnigent derives the clone
    # directory from the URL's last segment; mirror that rather than
    # letting a `None` reach the base and clone into a path named
    # after it.
    name = repo_name or repo_url.rstrip('/').rsplit('/', 1)[-1].removesuffix(
        '.git'
    )
    return {'repos': (repo_workspace(repo_url, repo_branch, name),)}
