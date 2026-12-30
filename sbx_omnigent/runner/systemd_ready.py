"""
Tell systemd when a run it started has passed its checks.

A project's agent starts a run with ``systemctl start`` on the
project's campaign unit (see "Runs an agent starts" in docs/CLOUD.md).
With ``Type=exec`` that returned 0 as soon as the runner's process
was running, so a run refused seconds later, for an expired Codex
login, looked to the agent like a run that started: it cannot read the
journal, and found out only when no planner came. The unit is
``Type=notify`` now, and ``systemctl start`` waits for this message.
The runner sends it once it has signed in, read its pipeline and
passed its disk and credential checks; a refusal before it ends the
process, and the agent's start fails.

The message is systemd's notify protocol (``sd_notify(3)``): one
datagram, ``READY=1``, to the socket ``$NOTIFY_SOCKET`` names. Written
here with the standard library, so the runner needs no binding to
libsystemd. Outside such a unit the variable is unset and nothing is
sent.
"""

from __future__ import annotations

import os
import socket
from collections.abc import MutableMapping

import click

#: The variable systemd sets for a ``Type=notify`` unit's process.
NOTIFY_SOCKET = 'NOTIFY_SOCKET'

_READY = b'READY=1'


def notify_ready(
    environ: MutableMapping[str, str] = os.environ,
) -> bool:
    """
    Tell systemd the run has started, if systemd is waiting to hear.

    The address is removed from *environ* once used, as
    ``sd_notify(3)`` does when asked to, so no process the runner
    starts can speak for the unit.

    :param environ: The environment; the process's own by default.
    :returns: Whether systemd was told: ``False`` outside a
        ``Type=notify`` unit.
    :raises click.ClickException: If the address is not one systemd
        gives, or the message cannot be sent. systemd would stop the
        run when its start timeout ran out, without the reason.
    """
    address = environ.pop(NOTIFY_SOCKET, '')
    if not address:
        return False
    if address.startswith('@'):
        address = '\0' + address[1:]
    elif not address.startswith('/'):
        raise click.ClickException(
            f'{NOTIFY_SOCKET} is {address!r}: systemd names an absolute '
            f'path or an abstract socket ("@...")'
        )
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.sendto(_READY, address)
    except OSError as exc:
        raise click.ClickException(
            f'the run passed its checks, but could not tell systemd '
            f'it has started: {exc}'
        ) from exc
    return True
