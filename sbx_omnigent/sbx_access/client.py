"""
A runner's side of the sbx service.

Whose sandboxes a listing shows is read from the socket's peer
credentials, not from the reply: the kernel says which user answered,
so a listing can only end leases filed under that user.
"""

from __future__ import annotations

import socket

import click

from sbx_omnigent import sbx_cli
from sbx_omnigent.sbx_access.peer import peer_of
from sbx_omnigent.sbx_access.protocol import (
    MAX_REPLY,
    ListSandboxes,
    Probe,
    ProtocolError,
    Reply,
    read_reply,
    write_request,
)
from sbx_omnigent.vm_budget.listing import Listing
from sbx_omnigent.vm_budget.record import BudgetError

#: Seconds the service may take beyond sbx's own budget for a call.
_MARGIN_S = 10.0


class ServiceError(click.ClickException):
    """The sbx service cannot be reached, or refused a request."""


class ServiceAccess:
    """
    sbx, reached through the service.

    :param path: The service's socket.
    """

    def __init__(self, path: str) -> None:
        self._path = path

    def probe(self) -> None:
        """
        Refuse unless the service's sbx answers.

        :raises ServiceError: If the service or its sbx does not.
        """
        reply, _uid = self._call(
            Probe(call='probe'), sbx_cli.PROBE_TIMEOUT_S + _MARGIN_S
        )
        if not reply.ok:
            raise ServiceError(f'the sbx service: {reply.error}')

    def listing(self) -> Listing:
        """
        The sandboxes the service's sbx lists.

        :returns: Them, named as the user the service runs as.
        :raises BudgetError: If they cannot be listed.
        """
        try:
            reply, uid = self._call(
                ListSandboxes(call='list'),
                sbx_cli.PROBE_TIMEOUT_S + _MARGIN_S,
            )
        except ServiceError as exc:
            raise BudgetError(exc.format_message()) from exc
        if not reply.ok or reply.sandboxes is None:
            raise BudgetError(f'the sbx service: {reply.error}')
        return Listing(uid, frozenset(reply.sandboxes))

    def _call(
        self, request: Probe | ListSandboxes, timeout_s: float
    ) -> tuple[Reply, int]:
        """
        Send one request and read its reply.

        :param request: The request.
        :param timeout_s: Seconds the whole exchange may take.
        :returns: The reply, and the uid of the user who answered.
        :raises ServiceError: If the service cannot be reached, or its
            reply cannot be read.
        """
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
                sock.settimeout(timeout_s)
                sock.connect(self._path)
                uid = peer_of(sock).uid
                sock.sendall(write_request(request))
                return read_reply(_read_line(sock)), uid
        except (OSError, ProtocolError) as exc:
            raise ServiceError(
                f'cannot use the sbx service at {self._path}: {exc}'
            ) from exc


def _read_line(sock: socket.socket) -> bytes:
    """
    The service's one reply line.

    :param sock: The connection.
    :returns: The line, without its newline.
    :raises ProtocolError: If it is too long or incomplete.
    """
    data = b''
    while b'\n' not in data:
        if len(data) > MAX_REPLY:
            raise ProtocolError('the reply is too long')
        chunk = sock.recv(65536)
        if not chunk:
            raise ProtocolError('the reply ended before its newline')
        data += chunk
    return data.split(b'\n', 1)[0]
