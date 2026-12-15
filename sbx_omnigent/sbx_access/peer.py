"""
Who is at the other end of a local socket, from the kernel.

The service learns who called from the connection's peer credentials
(:func:`peer_of`): the caller made the connection, so the kernel's
record of it names the caller.

A caller cannot learn who answered that way. The kernel records the
process that called ``listen()``, and when systemd opens the socket
(socket activation) that is systemd, as root, not the service that
answers. So a caller asks the kernel to attach the sender's
credentials to each part of the reply (``SO_PASSCRED``), and reads the
answering user from those (:func:`read_line`). Only a privileged
process can attach credentials other than its own.
"""

from __future__ import annotations

import socket
import struct
from dataclasses import dataclass

#: ``struct ucred``: pid, uid and gid, each a C int.
_UCRED = struct.Struct('3i')

#: How much of a reply one read takes.
_CHUNK = 65536


class PeerError(OSError):
    """The kernel cannot say who sent a reply, or it names several."""


@dataclass(frozen=True)
class Peer:
    """
    The process at the other end of a connected Unix socket.

    The kernel records it, so the process cannot claim to be anyone
    else.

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

    For the end that accepted the connection: the peer is the process
    that connected.

    :param sock: The connection.
    :returns: Its peer.
    :raises OSError: If the socket has no peer credentials. An
        unconnected socket reports process 0 and uid -1 rather than
        failing, so that is refused too.
    """
    raw = sock.getsockopt(
        socket.SOL_SOCKET, socket.SO_PEERCRED, _UCRED.size
    )
    return _peer(raw)


def hear_senders(sock: socket.socket) -> None:
    """
    Have the kernel attach the sender's credentials to what arrives.

    Called before connecting, so nothing arrives without them.

    :param sock: A Unix stream socket.
    """
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_PASSCRED, 1)


def read_line(sock: socket.socket, limit: int) -> tuple[bytes, Peer]:
    """
    One line, and the process that sent it.

    Every part read must carry the sender's credentials, all of one
    user: a part without them, or from another user, is refused rather
    than credited to anyone.

    :param sock: A connection that :func:`hear_senders` was called on.
    :param limit: Longest line accepted, in bytes.
    :returns: The line, without its newline, and its sender (as it
        sent the first part).
    :raises PeerError: If a part has no credentials, or they name more
        than one user.
    :raises EOFError: If the line ends before its newline.
    :raises ValueError: If it is longer than *limit*.
    """
    data = b''
    sender: Peer | None = None
    while True:
        if len(data) > limit:
            raise ValueError('the reply is too long')
        chunk, peer = _receive(sock)
        if not chunk:
            raise EOFError('the reply ended before its newline')
        if peer is None:
            raise PeerError(
                "the reply came without its sender's credentials"
            )
        if sender is None:
            sender = peer
        elif peer.uid != sender.uid:
            raise PeerError('the reply came from more than one user')
        data += chunk
        if b'\n' in data:
            return data.split(b'\n', 1)[0], sender


def _receive(sock: socket.socket) -> tuple[bytes, Peer | None]:
    """
    One read, with the credentials the kernel attached to it.

    :param sock: The connection.
    :returns: What was read, and its sender, or ``None`` when no
        credentials came with it.
    :raises OSError: If the read fails, or the credentials name no
        process.
    """
    data, ancillary, _flags, _address = sock.recvmsg(
        _CHUNK, socket.CMSG_SPACE(_UCRED.size)
    )
    if not data:
        # The end of the stream: no one sent it, and the kernel's
        # credentials for it name no process.
        return data, None
    for level, kind, raw in ancillary:
        if (
            level == socket.SOL_SOCKET
            and kind == socket.SCM_CREDENTIALS
            and len(raw) >= _UCRED.size
        ):
            return data, _peer(raw[:_UCRED.size])
    return data, None


def _peer(raw: bytes) -> Peer:
    """
    A ``struct ucred`` as a peer.

    :param raw: Its bytes.
    :returns: The peer.
    :raises OSError: If it names no process.
    """
    pid, uid, gid = _UCRED.unpack(raw)
    if pid <= 0 or uid < 0:
        raise OSError('the socket has no peer')
    return Peer(pid=pid, uid=uid, gid=gid)
