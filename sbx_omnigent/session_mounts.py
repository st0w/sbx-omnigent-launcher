"""
Which host folder a session's VM may mount, by who owns the session.

A pipeline session asks the server to mount a worktree by its path (the
mount sentinel, see :mod:`sbx_omnigent.launcher`). The server used to
check only that the path lay under its ``worktree_root``. On a host
where each project's runner has an account of its own, that let one
project's runner have a VM mount another project's worktree: nothing
tied the path to who asked.

``sandbox.sbx.run_roots`` ties them. It maps an Omnigent account (a
project's runner signs in as one) to the folder that project's runs live
in::

    sandbox:
      sbx:
        worktree_root: /path/to/worktrees
        run_roots:
          pipeline-example: /path/to/worktrees/runs/example

With it set, a session's owner decides what its VM may mount:

- an account it names, only a folder under that account's run root;
- any other account, only a folder under ``worktree_root`` that lies in
  no run root;
- an owner the server cannot learn, nothing.

Without it, any session may mount any folder under ``worktree_root``,
as before.

The owner comes from Omnigent's owner-credential hook: a launcher that
names an ``owner_credential_provider`` is handed a resolver for the
session owner's payload, from the deployment's ``owner_credentials``,
which the entrypoint fills with :func:`owner_payload`. That hook was
built for per-user cloud credentials. Omnigent replaces a deployment's
``owner_credentials`` with its own when a connection provider that acts
as its user (Databricks) is configured, and the resolver is then gone:
which is why an owner that cannot be learned mounts nothing.
"""

from __future__ import annotations

import dataclasses
import os
import posixpath
import re
from collections.abc import Callable, Mapping

import click
from omnigent.server.managed_hosts import ManagedSandboxDeployment

#: The provider name the launcher asks Omnigent to bind an owner for.
OWNER_PROVIDER = 'sbx-session-owner'

#: Omnigent's rule for an account's username (accounts_bootstrap).
_ACCOUNT = (
    r'^[a-z0-9][a-z0-9._-]{0,63}(@[a-z0-9.-]+\.[a-z]{2,})?$'
)

#: Resolves the session owner's payload, as Omnigent binds it.
Resolve = Callable[[], Mapping[str, object] | None]


def owner_payload(user_id: str) -> dict[str, object]:
    """
    The payload Omnigent hands the launcher for a session's owner.

    :param user_id: The owner's username, as Omnigent passes it.
    :returns: ``{"user": user_id}``.
    """
    return {'user': user_id}


def with_owner(
    deployment: ManagedSandboxDeployment,
) -> ManagedSandboxDeployment:
    """
    *deployment*, handing each launcher its session's owner.

    :param deployment: The sbx deployment.
    :returns: A copy whose ``owner_credentials`` resolve
        :data:`OWNER_PROVIDER` with :func:`owner_payload`.
    """
    return dataclasses.replace(
        deployment,
        owner_credentials={
            **deployment.owner_credentials,
            OWNER_PROVIDER: owner_payload,
        },
    )


def parse_run_roots(
    raw: object, worktree_root: str | None
) -> dict[str, str]:
    """
    Read ``sandbox.sbx.run_roots``.

    :param raw: Its value, or ``None`` when absent.
    :param worktree_root: ``sandbox.sbx.worktree_root``.
    :returns: Each account's run root; empty when absent.
    :raises ValueError: If it is not a mapping of account names to
        plain absolute folders, it is set without a worktree root, two
        roots overlap, or one holds the worktree root.
    """
    if raw is None:
        return {}
    where = "server config 'sandbox.sbx.run_roots'"
    if not isinstance(raw, dict) or not raw:
        raise ValueError(f'{where} must map account names to folders')
    if worktree_root is None:
        raise ValueError(f"{where} needs 'sandbox.sbx.worktree_root'")
    roots: dict[str, str] = {}
    for account, root in raw.items():
        roots[_account(account, where)] = _root(account, root, where)
    _refuse_overlaps(roots, worktree_root, where)
    return roots


def _account(account: object, where: str) -> str:
    """
    :returns: *account*, an Omnigent username.
    :raises ValueError: If it is not one.
    """
    if not isinstance(account, str) or not re.fullmatch(_ACCOUNT, account):
        raise ValueError(f'{where}: {account!r} is not an account name')
    return account


def _root(account: str, root: object, where: str) -> str:
    """
    :returns: *root*, an absolute folder below ``/``, written plainly.
    :raises ValueError: If it is not.
    """
    if (
        not isinstance(root, str)
        or not posixpath.isabs(root)
        or root == '/'
        or posixpath.normpath(root) != root
    ):
        raise ValueError(
            f'{where}: the run root of {account!r} must be an absolute '
            f'folder below /, written without . or .. ({root!r})'
        )
    return root


def _refuse_overlaps(
    roots: Mapping[str, str], worktree_root: str, where: str
) -> None:
    """
    Refuse run roots that overlap, or hold the worktree root.

    :raises ValueError: If any do.
    """
    seen: list[tuple[str, str]] = []
    for account, root in roots.items():
        if _within(worktree_root, root):
            raise ValueError(
                f'{where}: the run root of {account!r} holds the '
                f'worktree root'
            )
        for other, taken in seen:
            if _within(root, taken) or _within(taken, root):
                raise ValueError(
                    f'{where}: the run roots of {other!r} and '
                    f'{account!r} overlap'
                )
        seen.append((account, root))


def _within(path: str, root: str) -> bool:
    """:returns: Whether *path* is *root* or lies below it."""
    return path == root or path.startswith(root.rstrip('/') + '/')


def _below(path: str, root: str) -> bool:
    """:returns: Whether *path* lies strictly below *root*."""
    return path.startswith(root.rstrip('/') + '/')


class SessionMounts:
    """
    The mount rule for one launcher, and the owner it launches for.

    :param worktree_root: ``sandbox.sbx.worktree_root``, or ``None``.
    :param run_roots: Each account's run root; empty for none.
    """

    def __init__(
        self, worktree_root: str | None, run_roots: Mapping[str, str]
    ) -> None:
        self._worktree_root = worktree_root
        self._run_roots = dict(run_roots)
        self._resolve: Resolve | None = None

    @property
    def provider(self) -> str | None:
        """
        :returns: The owner provider to have Omnigent bind, when run
            roots are set; ``None`` otherwise, as before.
        """
        return OWNER_PROVIDER if self._run_roots else None

    def bind(self, resolve: Resolve) -> None:
        """
        Keep Omnigent's resolver for the session's owner.

        :param resolve: Returns the owner's payload.
        """
        self._resolve = resolve

    def owner(self) -> str | None:
        """
        :returns: The session owner's username, or ``None`` when no
            resolver was bound or it names none.
        """
        payload = self._resolve() if self._resolve is not None else None
        user = (payload or {}).get('user')
        return user if isinstance(user, str) and user else None

    def resolve(self, path: str) -> str:
        """
        The folder a session's VM may mount for *path*.

        Links are resolved first (``realpath``), so a link in a root
        cannot bring in a folder outside it, and ``..`` cannot climb
        out. A root itself is never mounted: that would show one VM
        every run in it.

        :param path: The absolute host path from the mount sentinel.
        :returns: The resolved folder.
        :raises click.ClickException: If it may not be mounted.
        """
        worktree_root = self._worktree_root
        if worktree_root is None:
            raise click.ClickException(
                "a mount sentinel was used but 'sandbox.sbx."
                "worktree_root' is not configured — set it to the "
                'directory that holds per-swarm worktrees'
            )
        real = os.path.realpath(path)
        if not os.path.isdir(real):
            raise click.ClickException(f'worktree path does not exist: {path}')
        if not self._run_roots:
            return _under_worktree_root(path, real, worktree_root)
        owner = self.owner()
        if owner is None:
            raise click.ClickException(
                f'cannot tell which account this session belongs to, so '
                f'it mounts no worktree while sandbox.sbx.run_roots is '
                f'set. Omnigent did not hand the launcher the session '
                f'owner: a connection provider that acts as its user '
                f'(such as Databricks) replaces the {OWNER_PROVIDER!r} '
                f'resolver.'
            )
        root = self._run_roots.get(owner)
        if root is not None:
            return self._under_run_root(path, real, owner, root)
        self._outside_run_roots(path, real, owner)
        return _under_worktree_root(path, real, worktree_root)

    def _under_run_root(
        self, path: str, real: str, owner: str, root: str
    ) -> str:
        """
        :returns: *real*, when strictly under *owner*'s run root.
        :raises click.ClickException: If it is not.
        """
        allowed = os.path.realpath(root)
        if not _below(real, allowed):
            raise click.ClickException(
                f'worktree path {path!r} resolves to {real!r}, which is '
                f'not under the run root of {owner!r} ({allowed!r}), '
                f'the only folder its sessions may mount'
            )
        return real

    def _outside_run_roots(self, path: str, real: str, owner: str) -> None:
        """
        Refuse a folder in a run root to an owner it is not for.

        :raises click.ClickException: If *real* lies in one.
        """
        for account, root in self._run_roots.items():
            if _within(real, os.path.realpath(root)):
                raise click.ClickException(
                    f'worktree path {path!r} resolves to {real!r}, in the '
                    f'run root of {account!r}; a session of {owner!r} '
                    f'may not mount it'
                )


def _under_worktree_root(path: str, real: str, worktree_root: str) -> str:
    """
    :param path: The path asked for.
    :param real: It, resolved.
    :param worktree_root: ``sandbox.sbx.worktree_root``.
    :returns: *real*, when strictly under the worktree root.
    :raises click.ClickException: If it is not.
    """
    root = os.path.realpath(worktree_root)
    if not _below(real, root):
        raise click.ClickException(
            f'worktree path {path!r} resolves to {real!r}, which '
            f'is not under the allowed root {root!r}'
        )
    return real
