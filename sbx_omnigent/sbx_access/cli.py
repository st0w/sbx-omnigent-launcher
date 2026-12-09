"""
``omni-sbx-service``: the sbx service, started by a systemd socket.

systemd owns the socket, so its path, owner and mode are set where the
host is set up, and the service never creates or removes it. Only the
socket's peer credentials decide who is answered.
"""

from __future__ import annotations

import os
import socket
import stat
from collections.abc import Mapping

import click

from sbx_omnigent.sbx_access import config
from sbx_omnigent.sbx_access.calls import Sbx
from sbx_omnigent.sbx_access.service import serve
from sbx_omnigent.sbx_access.vms import Vms

#: The first file descriptor systemd passes (``SD_LISTEN_FDS_START``).
_FIRST_FD = 3


def systemd_listener(
    environ: Mapping[str, str] | None = None, fd: int = _FIRST_FD
) -> socket.socket:
    """
    The one listening socket systemd passed this process.

    :param environ: The environment (injected in tests).
    :param fd: Where systemd puts it (injected in tests).
    :returns: The socket.
    :raises click.ClickException: If systemd passed none, or more than
        one, or it is not a Unix stream socket.
    """
    env = os.environ if environ is None else environ
    if env.get('LISTEN_PID') != str(os.getpid()) or env.get(
        'LISTEN_FDS'
    ) != '1':
        raise click.ClickException(
            'omni-sbx-service is started by its systemd socket unit, '
            'which passes it one listening socket'
        )
    info = os.fstat(fd)
    if not stat.S_ISSOCK(info.st_mode):
        raise click.ClickException(
            'the descriptor systemd passed is not a socket'
        )
    listener = socket.socket(fileno=fd)
    if (
        listener.family != socket.AF_UNIX
        or listener.type != socket.SOCK_STREAM
    ):
        listener.close()
        raise click.ClickException(
            'the socket systemd passed must be a Unix stream socket'
        )
    return listener


@click.command()
@click.option(
    '--config',
    'config_path',
    required=True,
    help="The users answered, their run roots, and the server's "
    'worktree root; owned by root.',
)
def main(config_path: str) -> None:
    """Do sbx work for the runners the config names."""
    try:
        settings = config.load(config_path)
    except config.ConfigError as exc:
        raise click.ClickException(str(exc)) from exc
    for caller in settings.callers.values():
        click.echo(
            f'[sbx-service] answering {caller.user} for {caller.project}'
        )
    serve(
        systemd_listener(),
        settings.callers,
        sbx=Sbx(vms=Vms.at(settings.worktree_root)),
        say=click.echo,
    )
