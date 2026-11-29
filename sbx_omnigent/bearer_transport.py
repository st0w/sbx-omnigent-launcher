"""How the runner's requests reach the server, with a login or without.

With a login, :class:`BearerTransport` puts its token on each request
and renews it once when the server refuses it; where the token comes
from is :mod:`sbx_omnigent.server_auth`'s job. Without one, which is
all a server without accounts needs, :class:`NoLoginTransport` sends
nothing extra and turns the server's refusal into the fix.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Protocol

from sbx_omnigent.swarm_session import SwarmSessionError, Transport

#: The status the server answers a missing or dead token with.
_UNAUTHORIZED = 401


class ServerRefusedToken(SwarmSessionError):
    """The server refused even a freshly renewed token."""


class ServerNeedsLogin(SwarmSessionError):
    """A server with accounts refused a runner that has no login."""


class TokenSource(Protocol):
    """What :class:`BearerTransport` needs from a token."""

    def current(self) -> str:
        """:returns: A token to send now."""
        ...

    def refresh(self, refused: str) -> str:
        """:returns: A token to replace *refused*."""
        ...


class BearerTransport:
    """
    A :class:`~sbx_omnigent.swarm_session.Transport` that signs in.

    Sends the token on every request. A request refused with a 401 is
    retried once with a renewed token: the server checks the token
    before it acts on a request, so a refused POST did nothing and is
    safe to send again.

    :param inner: The transport that does the HTTP.
    :param token: The token to send.
    """

    def __init__(self, inner: Transport, token: TokenSource) -> None:
        self._inner = inner
        self._token = token

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        body: bytes | None,
        timeout: float,
    ) -> tuple[int, bytes]:
        """
        Perform a request with the token.

        :param method: HTTP verb.
        :param url: Absolute URL.
        :param headers: Request headers; not modified.
        :param body: Raw request body, or ``None``.
        :param timeout: Socket timeout in seconds.
        :returns: ``(status_code, response_body)``.
        :raises LoginFailed: When the login can't give a token.
        :raises ServerRefusedToken: When a renewed token is refused too.
        """
        sent = self._token.current()
        status, data = self._inner.request(
            method, url, headers=_with(headers, sent), body=body,
            timeout=timeout,
        )
        if status != _UNAUTHORIZED:
            return status, data
        status, data = self._inner.request(
            method, url, headers=_with(headers, self._token.refresh(sent)),
            body=body, timeout=timeout,
        )
        if status == _UNAUTHORIZED:
            raise ServerRefusedToken(
                f'{method} {url} was refused (HTTP 401) even with a newly '
                f'renewed login token; see the server log'
            )
        return status, data

    def iter_lines(
        self, url: str, *, headers: dict[str, str], read_timeout: float
    ) -> Iterator[str]:
        """
        Open a streaming GET with the token.

        :param url: Absolute stream URL.
        :param headers: Request headers; not modified.
        :param read_timeout: Per-read socket timeout.
        :returns: Iterator of decoded lines.
        """
        return self._inner.iter_lines(
            url, headers=_with(headers, self._token.current()),
            read_timeout=read_timeout,
        )


class NoLoginTransport:
    """
    A :class:`~sbx_omnigent.swarm_session.Transport` with no login.

    Sends each request as it is. A server with accounts answers every
    one with a 401, which on its own reads like a server fault, so the
    first is raised with what to pass instead.

    :param inner: The transport that does the HTTP.
    """

    def __init__(self, inner: Transport) -> None:
        self._inner = inner

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        body: bytes | None,
        timeout: float,
    ) -> tuple[int, bytes]:
        """
        Perform a request with no token.

        :param method: HTTP verb.
        :param url: Absolute URL.
        :param headers: Request headers.
        :param body: Raw request body, or ``None``.
        :param timeout: Socket timeout in seconds.
        :returns: ``(status_code, response_body)``.
        :raises ServerNeedsLogin: When the server asks for a login.
        """
        status, data = self._inner.request(
            method, url, headers=headers, body=body, timeout=timeout,
        )
        if status == _UNAUTHORIZED:
            raise ServerNeedsLogin(
                f'{method} {url} was refused (HTTP 401): the server has '
                f'accounts, so the runner needs a login. Pass '
                f'--login-home (OMNI_LOGIN_HOME); see "Servers with '
                f'accounts" in docs/PIPELINES.md'
            )
        return status, data

    def iter_lines(
        self, url: str, *, headers: dict[str, str], read_timeout: float
    ) -> Iterator[str]:
        """
        Open a streaming GET with no token.

        :param url: Absolute stream URL.
        :param headers: Request headers.
        :param read_timeout: Per-read socket timeout.
        :returns: Iterator of decoded lines.
        """
        return self._inner.iter_lines(
            url, headers=headers, read_timeout=read_timeout
        )


def _with(headers: dict[str, str], token: str) -> dict[str, str]:
    """
    A copy of *headers* carrying *token*.

    :param headers: The caller's headers.
    :param token: The token.
    :returns: The headers to send.
    """
    return {**headers, 'Authorization': f'Bearer {token}'}
