"""Sign the runner in to an Omnigent server that has accounts.

A server started with ``OMNIGENT_AUTH_ENABLED=1`` refuses every request
that carries no token, so a runner that sends none fails on its first
call with a bare 401. The runner signs in as a dedicated, non-admin
account, through the login ``omnigent login`` stores: the operator
logs in once as the runner's OS user, and the runner reads that login
with Omnigent's own helpers and sends its token with every request.

Machine sign-in (the client-credentials grant Omnigent 0.23.0 added)
came first and is gone. It signs in, but on a server with accounts the
server starts a session's VM only when the session's owner is a live
account, and a machine client is not one: the first unattended run's
planner was refused with "session no longer has an active account
owner". An account of the same name would not help either, because
the server never ties a machine token to an account.

Why the stored login works for an unattended runner:

- Its refresh token does not change when used, so two runners sharing
  one login cannot invalidate each other. Omnigent renews the hour-long
  access token from it under a file lock.
- It lasts 30 days (the server's ``OMNIGENT_GRANT_MAX_LIFETIME_DAYS``),
  after which the runner stops with the command to log in again, and
  ``--resume`` continues the run.
- ``omnigent login`` writes a ``server:`` default into
  ``$HOME/.omnigent/config.yaml``, so the login runs with ``HOME`` set
  to a folder of its own: for the server's OS user, the real home holds
  the server's own config. :class:`LoginHome` is that folder.

Every VM agent acts as the account that owns its session, so the runner
refuses to start signed in as an admin (:func:`signed_in_account`).
"""

from __future__ import annotations

import json
import os
import stat
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, TypeVar

from omnigent.cli_auth import (
    REFRESH_MIN_REMAINING_SECONDS,
    load_token,
    refresh_stored_token,
    stored_token_status,
)

from sbx_omnigent.swarm_session import SwarmSessionError, Transport

#: Omnigent's variable naming the folder its login store lives in.
_DATA_DIR_ENV = 'OMNIGENT_DATA_DIR'

#: Omnigent's login store, inside that folder.
_TOKEN_FILE = 'auth_tokens.json'

_T = TypeVar('_T')


class LoginFailed(SwarmSessionError):
    """The runner has no usable login for the server."""


@dataclass(frozen=True)
class LoginHome:
    """
    The ``HOME`` that ``omnigent login`` ran with for the runner.

    :param path: That folder. Omnigent keeps the login in its
        ``.omnigent`` folder.
    :raises ValueError: For a relative path.
    """

    path: Path

    def __post_init__(self) -> None:
        if not self.path.is_absolute():
            raise ValueError(
                f'the login home must be an absolute path: {self.path}'
            )

    @property
    def data_dir(self) -> Path:
        """:returns: The folder holding Omnigent's login store."""
        return self.path / '.omnigent'

    def login_command(self, server: str) -> str:
        """
        The command that logs the runner in again.

        :param server: The server URL, exactly as the runner gets it.
        :returns: The command, to run as the runner's OS user.
        """
        return f'env HOME={self.path} omnigent login {server}'


class StoredLogin(Protocol):
    """What :class:`LoginToken` needs from Omnigent's login store."""

    def load(self, server: str) -> str | None:
        """:returns: A stored token not near expiry, or ``None``."""
        ...

    def renew(self, server: str) -> str | None:
        """:returns: A renewed token, or ``None`` when it can't be."""
        ...

    def status(self, server: str) -> str:
        """:returns: ``'ok'``, ``'expired'`` or ``'absent'``."""
        ...


class OmnigentLoginStore:
    """
    Omnigent's login store in one :class:`LoginHome`.

    Omnigent's helpers find the store through ``OMNIGENT_DATA_DIR``, so
    each call sets it for its duration and puts it back, so the git,
    gh and sbx commands the runner starts never inherit it.
    :class:`LoginToken` makes the calls one at a time.

    :param home: The login home.
    """

    def __init__(self, home: LoginHome) -> None:
        self._data_dir = str(home.data_dir)

    def load(self, server: str) -> str | None:
        """
        The stored token, unless it has under a minute and a half left.

        :param server: The server URL.
        :returns: The token, or ``None``.
        """
        return self._in_store(lambda: load_token(
            server, min_remaining_seconds=REFRESH_MIN_REMAINING_SECONDS
        ))

    def renew(self, server: str) -> str | None:
        """
        Renew the access token from the login's refresh token.

        :param server: The server URL.
        :returns: The renewed token, or ``None`` when the login is past
            its lifetime, revoked or holds no refresh token.
        """
        return self._in_store(lambda: refresh_stored_token(server))

    def status(self, server: str) -> str:
        """
        Whether the store holds a login for *server*.

        :param server: The server URL.
        :returns: ``'ok'``, ``'expired'`` or ``'absent'``.
        """
        return self._in_store(lambda: stored_token_status(server))

    def _in_store(self, call: Callable[[], _T]) -> _T:
        """
        Run *call* with Omnigent pointed at this store.

        :param call: The helper call.
        :returns: What it returns.
        """
        before = os.environ.get(_DATA_DIR_ENV)
        os.environ[_DATA_DIR_ENV] = self._data_dir
        try:
            return call()
        finally:
            if before is None:
                del os.environ[_DATA_DIR_ENV]
            else:
                os.environ[_DATA_DIR_ENV] = before


def check_login_files(
    home: LoginHome, store: StoredLogin, server: str
) -> None:
    """
    Refuse a login store that is missing, shared, or for another server.

    :param home: The login home.
    :param store: Omnigent's login store in it.
    :param server: The server URL the runner was given.
    :raises LoginFailed: With what to fix.
    """
    tokens = home.data_dir / _TOKEN_FILE
    if not tokens.is_file():
        raise LoginFailed(
            f'no login is stored in {home.data_dir}. Log the runner in '
            f'as its OS user: {home.login_command(server)}'
        )
    for path in (home.data_dir, tokens):
        mode = os.stat(path).st_mode
        if mode & (stat.S_IRWXG | stat.S_IRWXO):
            raise LoginFailed(
                f'{path} is open to other users (mode '
                f"{stat.filemode(mode)}); it holds the runner's login, "
                f'so allow only its owner'
            )
    if store.status(server) == 'absent':
        raise LoginFailed(
            f'{tokens} holds no login for {server}. The server URL must '
            f'match the one logged in to exactly. Log in with: '
            f'{home.login_command(server)}'
        )


class LoginToken:
    """
    The runner's token for one server, read from its stored login.

    :param server: The server URL.
    :param home: The login home, for the advice when the login is dead.
    :param store: Omnigent's login store.
    """

    def __init__(
        self, server: str, home: LoginHome, store: StoredLogin
    ) -> None:
        self._server = server
        self._home = home
        self._store = store
        self._lock = threading.Lock()

    def current(self) -> str:
        """
        The token to send now, renewed first when near expiry.

        :returns: The token.
        :raises LoginFailed: When the login can't be renewed.
        """
        with self._lock:
            token = self._store.load(self._server)
            if token is None:
                token = self._store.renew(self._server)
            if token is None:
                raise self._dead('has expired and could not be renewed')
            return token

    def refresh(self, refused: str) -> str:
        """
        Replace a token the server refused.

        :param refused: The token that was refused. When another worker
            has already renewed it, that renewal is returned.
        :returns: A token other than *refused*.
        :raises LoginFailed: When none can be had: a refused token that
            is not near expiry means the login itself is dead.
        """
        with self._lock:
            token = self._store.renew(self._server)
            if token is None or token == refused:
                raise self._dead('was refused by the server')
            return token

    def _dead(self, what: str) -> LoginFailed:
        """
        The error for a login that no renewal can save.

        :param what: What happened to it.
        :returns: The error, with the command that fixes it.
        """
        return LoginFailed(
            f"the runner's login to {self._server} {what}. A login "
            f'lasts 30 days unless the server sets '
            f'OMNIGENT_GRANT_MAX_LIFETIME_DAYS, and ends early if it is '
            f'revoked or the account re-registered. Log in again as the '
            f"runner's OS user, then continue with --resume: "
            f'{self._home.login_command(self._server)}'
        )


def signed_in_account(transport: Transport, server: str) -> str:
    """
    The account the runner is signed in as, refused if it is an admin.

    Every VM agent acts as the account that owns its session, so an
    admin login would hand every agent admin rights on the server.

    :param transport: A transport that sends the runner's token.
    :param server: The server URL.
    :returns: The account name.
    :raises LoginFailed: For an admin, or an answer naming no account.
    """
    url = f'{server.rstrip("/")}/v1/me'
    status, data = transport.request(
        'GET', url, headers={'Accept': 'application/json'}, body=None,
        timeout=30.0,
    )
    if status != 200:
        raise LoginFailed(
            f'GET {url} answered HTTP {status}; see the server log'
        )
    try:
        doc = json.loads(data)
    except ValueError:
        doc = None
    body = doc if isinstance(doc, dict) else {}
    account = body.get('user_id')
    if not isinstance(account, str) or not account:
        raise LoginFailed(f'GET {url} named no account for the login')
    if body.get('is_admin') is not False:
        raise LoginFailed(
            f'the runner is signed in as {account}, an admin. Every VM '
            f'agent acts as the account that owns its session, so log '
            f'the runner in as a dedicated non-admin account instead'
        )
    return account
