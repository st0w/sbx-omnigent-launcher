"""The pipeline runner's one client for the Omnigent server.

Built from the command's options: who to share each session with, and,
on a server with accounts, the login to sign in with. Checked while the
arguments are parsed or before any preflight, so a mistake in either
costs seconds.
"""

from __future__ import annotations

from pathlib import Path

import click

from sbx_omnigent.bearer_transport import (
    BearerTransport,
    NoLoginTransport,
)
from sbx_omnigent.server_auth import (
    LoginHome,
    LoginToken,
    OmnigentLoginStore,
    check_login_files,
    signed_in_account,
)
from sbx_omnigent.swarm_session import (
    SwarmSessionClient,
    Transport,
    UrllibTransport,
    check_account_name,
)


def share_target(
    ctx: click.Context, param: click.Parameter, value: str | None
) -> str | None:
    """
    Check ``--share-with`` while the arguments are parsed.

    :param ctx: The click context.
    :param param: The option.
    :param value: The account name, or ``None``.
    :returns: *value*.
    :raises click.BadParameter: For a name Omnigent would not accept.
    """
    if value is None:
        return None
    try:
        return check_account_name(value)
    except ValueError as exc:
        raise click.BadParameter(str(exc)) from exc


def require_login_for_sharing(
    login: LoginHome | None, share_with: str | None
) -> None:
    """
    Refuse ``--share-with`` without ``--login-home``.

    Sharing gives a person sessions owned by another account. A server
    without accounts has only its one local user, who sees every
    session already, so the share would mean nothing there, and the
    grant is untested against such a server.

    :param login: The login home, or ``None``.
    :param share_with: The account to share with, or ``None``.
    :raises click.UsageError: For a share with no login.
    """
    if share_with is not None and login is None:
        raise click.UsageError(
            '--share-with needs --login-home: sharing applies only on a '
            'server with accounts, where the runner signs in as its own '
            'account. On a server without accounts, leave both out'
        )


def login_home(value: str | None) -> LoginHome | None:
    """
    The login home ``--login-home`` names, if it names one.

    :param value: The option's value, already resolved to an absolute
        path by click, or ``None``.
    :returns: The login home, or ``None``.
    """
    return LoginHome(Path(value)) if value is not None else None


def server_transport(server: str, *, login: LoginHome | None) -> Transport:
    """
    The run's one connection to the Omnigent server.

    With a login, it signs in here, before any preflight, and asks the
    server which account that is: a missing, expired or admin login then
    fails in seconds, rather than after the egress check has booted a
    VM. Every request carries the token from then on (see
    :mod:`sbx_omnigent.server_auth`). Without one, nothing is sent,
    which is all a server without accounts needs, and a server with
    accounts is named as such at its first refusal.

    :param server: The server URL.
    :param login: The login home to sign in from, or ``None``.
    :returns: The transport every request of the run goes through.
    :raises LoginFailed: When the login is missing, shared with other
        users, expired, or an admin's, with what to fix.
    :raises ServerNeedsLogin: Later, when a server with accounts
        refuses a runner given no login.
    """
    inner = UrllibTransport()
    if login is None:
        return NoLoginTransport(inner)
    store = OmnigentLoginStore(login)
    check_login_files(login, store, server)
    transport = BearerTransport(inner, LoginToken(server, login, store))
    account = signed_in_account(transport, server)
    click.echo(f'[auth] signed in to {server} as {account}.')
    return transport


def session_client(
    server: str,
    *,
    transport: Transport,
    share_with: str | None,
    auto_approve: bool,
) -> SwarmSessionClient:
    """
    The run's client for sessions, over its one connection.

    :param server: The server URL.
    :param transport: From :func:`server_transport`.
    :param share_with: Account to share each session with, or ``None``.
    :param auto_approve: Answer interactive prompts in a turn.
    :returns: The client.
    """
    return SwarmSessionClient(
        server,
        transport=transport,
        auto_approve=auto_approve,
        share_with=share_with,
    )
