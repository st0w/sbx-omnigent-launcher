"""
A runner's side of the sbx service.

Whose sandboxes a listing shows is read from the credentials the
kernel attaches to the reply, not from the reply's text: the kernel
says which user answered, so a listing can only end leases filed under
that user (see :mod:`sbx_omnigent.sbx_access.peer`).

Every VM the service makes for this runner is named for the runner's
project, which the service says, and charged to room the runner set
aside for it (see :meth:`Ledger.claim_vm`). The service names a
pipeline image itself, so the tag this runner records for its VMs is
the service's. The verify gate's branch is packed here and sent after
the request, so the service never reads a folder of this runner's.
Reads of this runner's agent VMs are made by the service too, with
scripts it holds, and so are reads of the host sbx runs on: its disk,
and agy's token harvester. Files the VMs write in this runner's
worktrees belong to the service's user, which gives this runner
access to them when asked.
"""

from __future__ import annotations

import contextlib
import os
import socket
import tempfile
from collections.abc import Callable, Sequence
from typing import BinaryIO

import click
from pydantic import ValidationError

from sbx_omnigent import egress, image, sbx_cli, verify
from sbx_omnigent.gate_job import GateJob
from sbx_omnigent.pipeline.image_spec import ImageSpec
from sbx_omnigent.sbx_access import names
from sbx_omnigent.sbx_access.branch import (
    gate_budget_s,
    gate_request,
    outcome_of,
    pack,
)
from sbx_omnigent.sbx_access.host_client import ServiceHost
from sbx_omnigent.sbx_access.peer import hear_senders, read_line
from sbx_omnigent.sbx_access.protocol import (
    MAX_HOSTS,
    MAX_REPLY,
    MAX_REQUEST,
    AnyRequest,
    BuildImage,
    CheckEgress,
    ImageState,
    ListSandboxes,
    Probe,
    ProtocolError,
    Reply,
    WhoAmI,
    read_reply,
    write_request,
)
from sbx_omnigent.sbx_access.recipes import (
    MARGIN_S,
    ImageStatus,
    build_budget_s,
    recipe_of,
    tag_of,
)
from sbx_omnigent.sbx_access.tree_client import share_through
from sbx_omnigent.sbx_access.vm_read_client import ServiceReads
from sbx_omnigent.sbx_access.vm_reads import VmReads
from sbx_omnigent.vm_budget.ledger import Ledger
from sbx_omnigent.vm_budget.listing import Listing
from sbx_omnigent.vm_budget.record import BudgetError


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
        self._reads = ServiceReads(self._call)
        self._host = ServiceHost(self._call, self.listing)

    def probe(self) -> None:
        """
        Refuse unless the service's sbx answers.

        :raises ServiceError: If the service or its sbx does not.
        """
        reply, _uid = self._call(
            Probe(call='probe'), sbx_cli.PROBE_TIMEOUT_S + MARGIN_S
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
                sbx_cli.PROBE_TIMEOUT_S + MARGIN_S,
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
                WhoAmI(call='caller'), sbx_cli.PROBE_TIMEOUT_S + MARGIN_S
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
            + MARGIN_S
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

    def image_status(self, pipeline: str, spec: ImageSpec) -> ImageStatus:
        """
        The tag the service builds *spec* as, and whether it is built.

        A build of it under way is waited for, without room set aside.

        :param pipeline: The pipeline's name.
        :param spec: Its ``image:`` block.
        :returns: The tag, and whether sbx holds it.
        :raises ImageError: If the service cannot be reached, or
            refuses, or cannot say.
        """
        click.echo(
            '[image] asking the sbx service for the pipeline image; a '
            'build of it already under way is waited for.'
        )
        request = ImageState(
            call='image', pipeline=pipeline, recipe=recipe_of(spec)
        )
        reply = self._image_call(request, build_budget_s(spec))
        if reply.built is None:
            raise image.ImageError(
                'the sbx service did not say whether the image is built'
            )
        return ImageStatus(tag_of(reply), reply.built)

    def build_image(
        self, *, name: str, pipeline: str, spec: ImageSpec
    ) -> str:
        """
        Have the service build *spec*, unless it is built by then.

        Room for the build sandbox must already be set aside under
        *name* (see :meth:`room`).

        :param name: The build sandbox's name, from :meth:`box_name`.
        :param pipeline: The pipeline's name.
        :param spec: Its ``image:`` block.
        :returns: The tag the service saved it as.
        :raises ImageError: If the service cannot be reached, or
            refuses, or the build fails.
        """
        request = BuildImage(
            call='build-image', sandbox=name, pipeline=pipeline,
            recipe=recipe_of(spec),
        )
        # Another runner's build of the same tag may finish first.
        return tag_of(
            self._image_call(request, 2 * build_budget_s(spec))
        )

    def run_gate(
        self, *, name: str, workspace: str, job: GateJob
    ) -> verify.VerifyOutcome:
        """
        Have the service run the gate on the branch in *workspace*.

        The branch is packed here, with this runner's own access to its
        own files, and sent after the request: the service never reads
        a folder of this runner's. Room for the gate's VM must already
        be set aside under *name* (see :meth:`room`). The VM reaches
        the operator's allowlist, which the service reads itself, not
        ``job.egress``.

        :param name: The gate's sandbox name, from :meth:`box_name`.
        :param workspace: The clean clone of the branch.
        :param job: The gate.
        :returns: What the gate found.
        :raises VerifyError: If the branch cannot be packed, or the
            service cannot be reached, or refuses, or the gate cannot
            run.
        """
        # Beside the clone, on the run's disk: never a /tmp in memory.
        with tempfile.TemporaryFile(
            prefix='.omni-sbx-branch-',
            dir=os.path.dirname(os.path.normpath(workspace)),
        ) as packed:
            size = pack(workspace, packed)
            request = gate_request(name, job, size)
            try:
                reply, _uid = self._call(
                    request, gate_budget_s(job) + MARGIN_S, (packed, size)
                )
            except ServiceError as exc:
                raise verify.VerifyError(exc.format_message()) from exc
        if not reply.ok or reply.gate is None:
            raise verify.VerifyError(f'the sbx service: {reply.error}')
        return outcome_of(reply.gate, job)

    def vm_reads(self) -> VmReads:
        """
        :returns: Reads of this runner's agent VMs, made by the
            service, which reads a VM only when it mounts a folder
            under this runner's run root.
        """
        return self._reads

    def host(self) -> ServiceHost:
        """
        :returns: The facts about the service's host: its disk where
            sbx keeps VM images, and agy's token harvester, which the
            service's user runs and this runner never starts.
        """
        return self._host

    def share_tree(self, path: str) -> None:
        """
        Have the service give this runner what its VMs wrote in *path*.

        :param path: The tree, under this runner's run root.
        :raises click.ClickException: If the service cannot be reached,
            or refuses.
        """
        share_through(self._call, path)

    def _image_call(self, request: AnyRequest, timeout_s: float) -> Reply:
        """
        Ask the service about an image.

        :param request: The request.
        :param timeout_s: Seconds the whole exchange may take.
        :returns: The reply, when the service did what it asked.
        :raises ImageError: If the service cannot be reached, or
            refused.
        """
        try:
            reply, _uid = self._call(request, timeout_s)
        except ServiceError as exc:
            raise image.ImageError(exc.format_message()) from exc
        if not reply.ok:
            raise image.ImageError(f'the sbx service: {reply.error}')
        return reply

    def _call(
        self,
        request: AnyRequest,
        timeout_s: float,
        payload: tuple[BinaryIO, int] | None = None,
    ) -> tuple[Reply, int]:
        """
        Send one request and read its reply.

        :param request: The request.
        :param timeout_s: Seconds any one wait of the exchange may take.
        :param payload: A file and how many bytes of it, from its
            start, to send after the request; ``None`` for none.
        :returns: The reply, and the uid of the user who answered.
        :raises ServiceError: If the request is too long, or the
            service cannot be reached, or its reply cannot be read.
        """
        line = write_request(request)
        if len(line) > MAX_REQUEST:
            raise ServiceError(
                f'the request to the sbx service is {len(line):,} bytes; '
                f'it takes at most {MAX_REQUEST:,}'
            )
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
                sock.settimeout(timeout_s)
                # Not the socket's peer credentials: under socket
                # activation those name systemd, which made the socket.
                hear_senders(sock)
                sock.connect(self._path)
                sock.sendall(line)
                if payload is not None:
                    _send_payload(sock, *payload)
                reply, uid = _read_line(sock)
                return read_reply(reply), uid
        except (OSError, ProtocolError) as exc:
            raise ServiceError(
                f'cannot use the sbx service at {self._path}: {exc}'
            ) from exc


def _send_payload(sock: socket.socket, data: BinaryIO, size: int) -> None:
    """
    Send the first *size* bytes of *data* after a request.

    A service that refuses the request replies without reading them
    and hangs up, so the send stops there and its reply is read.

    :param sock: The connection.
    :param data: The file.
    :param size: How many bytes.
    :raises OSError: If the send fails for any other reason.
    """
    data.seek(0)
    with contextlib.suppress(BrokenPipeError, ConnectionResetError):
        sock.sendfile(data, 0, size)


def _read_line(sock: socket.socket) -> tuple[bytes, int]:
    """
    The service's one reply line, and the user who sent it.

    :param sock: The connection, hearing its senders.
    :returns: The line, without its newline, and the sender's uid.
    :raises ProtocolError: If it is too long or incomplete.
    :raises OSError: If the kernel cannot say who sent it, or it
        names more than one user.
    """
    try:
        data, sender = read_line(sock, MAX_REPLY)
    except (EOFError, ValueError) as exc:
        raise ProtocolError(str(exc)) from exc
    return data, sender.uid
