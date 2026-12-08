"""
The sbx service's accept loop: one request per connection.

Each connection is answered on its own thread, so a slow build does not
hold up a listing; at most :data:`MAX_CONNECTIONS` are answered at
once, and more are turned away rather than queued without limit. The
caller is known by the socket's peer credentials before a byte of its
request is read, and a user the config does not name is refused.
"""

from __future__ import annotations

import socket
import threading
from collections.abc import Callable, Mapping

from sbx_omnigent.sbx_access.calls import Sbx, answer
from sbx_omnigent.sbx_access.config import Caller
from sbx_omnigent.sbx_access.peer import peer_of
from sbx_omnigent.sbx_access.protocol import (
    MAX_REQUEST,
    ProtocolError,
    Reply,
    read_request,
    write_reply,
)

#: Connections answered at once.
MAX_CONNECTIONS = 16

#: Seconds a caller has to send its whole request.
READ_TIMEOUT_S = 10.0

#: Seconds between checks of the stop event while no caller connects.
_ACCEPT_POLL_S = 0.5


def serve(
    listener: socket.socket,
    callers: Mapping[int, Caller],
    *,
    sbx: Sbx,
    say: Callable[[str], None],
    stop: threading.Event | None = None,
) -> None:
    """
    Answer callers until *stop* is set.

    :param listener: A listening Unix stream socket.
    :param callers: The users answered, by uid.
    :param sbx: The sbx work.
    :param say: Where each request and its outcome is logged.
    :param stop: Ends the loop when set; ``None`` runs forever.
    """
    slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
    listener.settimeout(_ACCEPT_POLL_S)
    while stop is None or not stop.is_set():
        try:
            conn, _addr = listener.accept()
        except TimeoutError:
            continue
        if not slots.acquire(blocking=False):
            _refuse(conn, 'the sbx service is busy; try again', say)
            continue
        threading.Thread(
            target=_answer_and_free,
            args=(conn, callers, sbx, say, slots),
            daemon=True,
        ).start()


def _answer_and_free(
    conn: socket.socket,
    callers: Mapping[int, Caller],
    sbx: Sbx,
    say: Callable[[str], None],
    slots: threading.BoundedSemaphore,
) -> None:
    """
    Answer one connection, then free its slot.

    :param conn: The connection.
    :param callers: The users answered, by uid.
    :param sbx: The sbx work.
    :param say: Where the outcome is logged.
    :param slots: The connection slots.
    """
    try:
        handle(conn, callers, sbx=sbx, say=say)
    finally:
        slots.release()


def handle(
    conn: socket.socket,
    callers: Mapping[int, Caller],
    *,
    sbx: Sbx,
    say: Callable[[str], None],
) -> None:
    """
    Answer one connection and close it.

    :param conn: The connection.
    :param callers: The users answered, by uid.
    :param sbx: The sbx work.
    :param say: Where the request and its outcome are logged.
    """
    with conn:
        try:
            uid = peer_of(conn).uid
        except OSError as exc:
            _refuse(conn, f'cannot tell who is calling: {exc}', say)
            return
        caller = callers.get(uid)
        if caller is None:
            _refuse(conn, f'uid {uid} is not a user this service answers', say)
            return
        try:
            request = read_request(_read_line(conn))
        except ProtocolError as exc:
            _refuse(conn, f'{caller.user}: {exc}', say)
            return
        reply = answer(request, sbx)
        outcome = 'ok' if reply.ok else f'failed: {reply.error}'
        say(f'[sbx-service] {caller.user} {request.call}: {outcome}')
        _send(conn, reply, say)


def _read_line(conn: socket.socket) -> bytes:
    """
    The caller's one request line.

    :param conn: The connection.
    :returns: The line, without its newline.
    :raises ProtocolError: If it is too long, incomplete, or slow.
    """
    conn.settimeout(READ_TIMEOUT_S)
    data = b''
    try:
        while b'\n' not in data:
            if len(data) > MAX_REQUEST:
                raise ProtocolError('the request is too long')
            chunk = conn.recv(4096)
            if not chunk:
                raise ProtocolError('the request ended before its newline')
            data += chunk
    except TimeoutError as exc:
        raise ProtocolError('the request took too long to arrive') from exc
    line = data.split(b'\n', 1)[0]
    if len(line) > MAX_REQUEST:
        raise ProtocolError('the request is too long')
    return line


def _refuse(
    conn: socket.socket, why: str, say: Callable[[str], None]
) -> None:
    """
    Tell the caller no, and log it.

    :param conn: The connection, closed here.
    :param why: The reason.
    :param say: Where it is logged.
    """
    say(f'[sbx-service] refused: {why}')
    with conn:
        _send(conn, Reply(ok=False, error=why), say)


def _send(
    conn: socket.socket, reply: Reply, say: Callable[[str], None]
) -> None:
    """
    Send a reply; a caller that has gone is logged, not raised.

    :param conn: The connection.
    :param reply: The reply.
    :param say: Where a failed send is logged.
    """
    try:
        conn.sendall(write_reply(reply))
    except OSError as exc:
        say(f'[sbx-service] the caller left before its reply: {exc}')
