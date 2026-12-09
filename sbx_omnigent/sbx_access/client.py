"""
A runner's side of the sbx service.

Whose sandboxes a listing shows is read from the socket's peer
credentials, not from the reply: the kernel says which user answered,
so a listing can only end leases filed under that user.

Every VM the service makes for this runner is named for the runner's
project, which the service says, and charged to room the runner set
aside for it (see :meth:`Ledger.claim_vm`).
"""

from __future__ import annotations

import contextlib
import socket
from collections.abc import Callable, Sequence

import click
from pydantic import ValidationError

from sbx_omnigent import egress, sbx_cli
from sbx_omnigent.sbx_access import names
from sbx_omnigent.sbx_access.peer import peer_of
from sbx_omnigent.sbx_access.protocol import (
    MAX_HOSTS,
    MAX_REPLY,
    AnyRequest,
    CheckEgress,
    ListSandboxes,
    Probe,
    ProtocolError,
    Reply,
    WhoAmI,
    read_reply,
    write_request,
)
from sbx_omnigent.vm_budget.ledger import Ledger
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
        self._project: str | None = None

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

    def project(self) -> str:
        """
        This runner's project, as the service knows it.

        :returns: It.
        :raises ServiceError: If the service cannot say.
        """
        if self._project is None:
            reply, _uid = self._call(
                WhoAmI(call='caller'), sbx_cli.PROBE_TIMEOUT_S + _MARGIN_S
            )
            if not reply.ok or reply.project is None:
                raise ServiceError(f'the sbx service: {reply.error}')
            self._project = reply.project
        return self._project

    def box_name(self, kind: str, *parts: str) -> str:
        """
        A unique name for a VM of *kind*, carrying this project.

        :param kind: What it is for, e.g. ``"egress-check"``.
        :param parts: The rest of its stem.
        :returns: The name.
        :raises ServiceError: If the service cannot say the project.
        """
        return names.box_name(kind, self.project(), *parts)

    def room(
        self,
        ledger: Ledger,
        sandbox: str,
        *,
        memory: str | None,
        waiting: Callable[[float], None] | None,
    ) -> contextlib.AbstractContextManager[None]:
        """
        Room set aside for a VM the service makes for this runner.

        :param ledger: The host's VM budget.
        :param sandbox: The VM's name.
        :param memory: Its ``--memory`` value.
        :param waiting: Told how long it has waited for room.
        :returns: The claim, held for the block.
        """
        return ledger.claim_vm(sandbox, memory=memory, waiting=waiting)

    def check_egress(
        self, *, name: str, hosts: Sequence[str], image: str
    ) -> tuple[egress.HostVerdict, ...]:
        """
        Have the service ask sbx about each host.

        The service scopes the check by the operator's allowlist, which
        it reads itself.

        :param name: The check sandbox's name, from :meth:`box_name`.
        :param hosts: The pipeline's declared hosts.
        :param image: The image to make it from.
        :returns: One verdict per host.
        :raises EgressCheckError: If the service cannot be reached, or
            refuses, or the check cannot run.
        """
        timeout_s = (
            sbx_cli.CREATE_TIMEOUT_S
            + sbx_cli.MANAGE_TIMEOUT_S * (len(hosts) + 2)
            + _MARGIN_S
        )
        try:
            request = CheckEgress(
                call='check-egress', sandbox=name, image=image,
                hosts=tuple(hosts),
            )
        except ValidationError as exc:
            raise egress.EgressCheckError(
                f'the sbx service cannot check {len(hosts)} host(s) from '
                f'image {image!r}: it takes plain host names and image '
                f'references, at most {MAX_HOSTS} hosts'
            ) from exc
        try:
            reply, _uid = self._call(request, timeout_s)
        except ServiceError as exc:
            raise egress.EgressCheckError(exc.format_message()) from exc
        if not reply.ok or reply.verdicts is None:
            raise egress.EgressCheckError(f'the sbx service: {reply.error}')
        return tuple(
            egress.HostVerdict(v.host, v.allowed, v.reason)
            for v in reply.verdicts
        )

    def _call(
        self, request: AnyRequest, timeout_s: float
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
