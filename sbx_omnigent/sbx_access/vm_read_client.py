"""
A runner's reads of its agent VMs, made by the sbx service.

Like the reads a runner makes itself (see
:mod:`sbx_omnigent.sbx_access.vm_reads`), none raises: a service that
cannot be reached, or refuses, reads as nothing. A refusal is said
once, though, since every read after it is refused the same way and a
run root the service does not know would otherwise leave every pane
quietly missing.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Literal

import click

from sbx_omnigent import guest_log, harness_versions, pane, sbx_cli
from sbx_omnigent.sbx_access.protocol import AnyRequest, ReadVm, Reply
from sbx_omnigent.sbx_access.recipes import MARGIN_S

#: Sends one request with a time budget: the reply, and who answered.
Call = Callable[[AnyRequest, float], tuple[Reply, int]]

#: What one read may take: the listing that checks the VM is the
#: caller's, the slowest read, and a margin.
READ_BUDGET_S = (
    sbx_cli.PROBE_TIMEOUT_S
    + max(
        pane.DEFAULT_TIMEOUT_S,
        harness_versions.DEFAULT_TIMEOUT_S,
        guest_log.DEFAULT_TIMEOUT_S,
    )
    + MARGIN_S
)


class ServiceReads:
    """
    The reads, asked of the sbx service.

    :param call: Sends a request to the service.
    :param say: Where a refusal is said; ``None`` for the console.
    """

    def __init__(
        self, call: Call, say: Callable[[str], None] | None = None
    ) -> None:
        self._call = call
        self._say = say if say is not None else _echo
        self._told: set[str] = set()

    def pane(self, sandbox: str) -> str | None:
        """
        :param sandbox: The VM's name.
        :returns: Its TUI pane, or ``None``.
        """
        reply = self._read(sandbox, 'pane')
        return reply.text if reply is not None else None

    def versions(self, sandbox: str) -> dict[str, str]:
        """
        :param sandbox: The VM's name.
        :returns: Its harness CLI versions; empty when none were read.
        """
        reply = self._read(sandbox, 'versions')
        if reply is None or reply.versions is None:
            return {}
        return {
            cli: version
            for cli, version in reply.versions.items()
            if cli in harness_versions.CLIS
        }

    def auth_failure(self, sandbox: str) -> str | None:
        """
        :param sandbox: The VM's name.
        :returns: The phrase from :data:`guest_log.AUTH_SIGNALS` its
            runner log shows, or ``None``; anything else the service
            says is dropped.
        """
        reply = self._read(sandbox, 'auth-failure')
        if reply is None or reply.text not in guest_log.AUTH_SIGNALS:
            return None
        return reply.text

    def _read(
        self,
        sandbox: str,
        what: Literal['pane', 'versions', 'auth-failure'],
    ) -> Reply | None:
        """
        Ask the service for one read.

        :param sandbox: The VM's name.
        :param what: The read.
        :returns: The reply when the service made the read, else
            ``None``, saying why the first time.
        """
        try:
            request = ReadVm(call='read-vm', sandbox=sandbox, what=what)
        except ValueError:
            self._tell(f'{sandbox!r} is not a name the sbx service reads')
            return None
        try:
            reply, _uid = self._call(request, READ_BUDGET_S)
        except click.ClickException as exc:
            self._tell(exc.format_message())
            return None
        if not reply.ok:
            self._tell(f'the sbx service: {reply.error}')
            return None
        return reply

    def _tell(self, why: str) -> None:
        """
        Say why a VM could not be read, once per reason.

        :param why: The reason.
        """
        if why in self._told:
            return
        self._told.add(why)
        self._say(
            f'[sbx-service] cannot read an agent VM: {why}. Its pane, '
            f'versions and log go unread while this lasts.'
        )


def _echo(line: str) -> None:
    """
    Say *line* on the console, looked up when said.

    :param line: The line.
    """
    click.echo(line)
