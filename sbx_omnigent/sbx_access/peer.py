"""Who is at the other end of a local socket, from the kernel."""

from __future__ import annotations

import socket
import struct
from dataclasses import dataclass

#: ``struct ucred``: pid, uid and gid, each a C int.
_UCRED = struct.Struct('3i')


@dataclass(frozen=True)
class Peer:
    """
    The process at the other end of a connected Unix socket.

    The kernel records it when the connection is made, so the process
    cannot claim to be anyone else.

    :param pid: Its process id.
    :param uid: Its effective user id.
    :param gid: Its effective group id.
    """

    pid: int
    uid: int
    gid: int


def peer_of(sock: socket.socket) -> Peer:
    """
    The peer of a connected Unix stream socket.

    :param sock: The connection.
    :returns: Its peer.
    :raises OSError: If the socket has no peer credentials. An
        unconnected socket reports process 0 and uid -1 rather than
        failing, so that is refused too.
    """
    raw = sock.getsockopt(
        socket.SOL_SOCKET, socket.SO_PEERCRED, _UCRED.size
    )
    pid, uid, gid = _UCRED.unpack(raw)
    if pid <= 0 or uid < 0:
        raise OSError('the socket has no peer')
    return Peer(pid=pid, uid=uid, gid=gid)
