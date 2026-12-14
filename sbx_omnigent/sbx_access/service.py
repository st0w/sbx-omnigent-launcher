"""
The sbx service's accept loop: one request per connection.

Each connection is answered on its own thread, so a slow build does not
hold up a listing; at most :data:`MAX_CONNECTIONS` are answered at
once, and more are turned away rather than queued without limit. No
caller may hold more than :data:`MAX_PER_CALLER` of them, so one
project's runner cannot keep another's waiting. The caller is known by
the socket's peer credentials before a byte of its request is read,
and a user the config does not name is refused.
"""

from __future__ import annotations

import socket
import threading
from collections.abc import Callable, Mapping

from sbx_omnigent.sbx_access.calls import Sbx, answer
from sbx_omnigent.sbx_access.config import Caller
from sbx_omnigent.sbx_access.gate_protocol import RunGate
from sbx_omnigent.sbx_access.host_protocol import AskHost
from sbx_omnigent.sbx_access.peer import peer_of
from sbx_omnigent.sbx_access.protocol import (
    MAX_REQUEST,
    AnyRequest,
    BuildImage,
    CheckEgress,
    ProtocolError,
    ReadVm,
    Reply,
    read_request,
    write_reply,
)
from sbx_omnigent.sbx_access.tree_protocol import ShareTree
from sbx_omnigent.sbx_access.uploads import Upload

#: Connections answered at once.
MAX_CONNECTIONS = 32

#: Connections one caller may have answered at once.
MAX_PER_CALLER = 8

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
    per_caller = PerCaller(MAX_PER_CALLER)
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
            args=(conn, callers, sbx, say, slots, per_caller),
            daemon=True,
        ).start()


class PerCaller:
    """
    How many connections each caller has open, capped.

    :param limit: The most one caller may have.
    """

    def __init__(self, limit: int) -> None:
        self._limit = limit
        self._lock = threading.Lock()
        self._open: dict[int, int] = {}

    def take(self, uid: int) -> bool:
        """
        Count one more connection for *uid*, if it is under the cap.

        :param uid: The caller.
        :returns: Whether it was.
        """
        with self._lock:
            if self._open.get(uid, 0) >= self._limit:
                return False
            self._open[uid] = self._open.get(uid, 0) + 1
            return True

    def give(self, uid: int) -> None:
        """
        Count one connection of *uid*'s as closed.

        :param uid: The caller.
        """
        with self._lock:
            left = self._open.get(uid, 0) - 1
            if left > 0:
                self._open[uid] = left
            else:
                self._open.pop(uid, None)


def _answer_and_free(
    conn: socket.socket,
    callers: Mapping[int, Caller],
    sbx: Sbx,
    say: Callable[[str], None],
    slots: threading.BoundedSemaphore,
    per_caller: PerCaller,
) -> None:
    """
    Answer one connection, then free its slot.

    :param conn: The connection.
    :param callers: The users answered, by uid.
    :param sbx: The sbx work.
    :param say: Where the outcome is logged.
    :param slots: The connection slots.
    :param per_caller: Each caller's open connections.
    """
    try:
        handle(conn, callers, sbx=sbx, say=say, per_caller=per_caller)
    finally:
        slots.release()


def handle(
    conn: socket.socket,
    callers: Mapping[int, Caller],
    *,
    sbx: Sbx,
    say: Callable[[str], None],
    per_caller: PerCaller | None = None,
) -> None:
    """
    Answer one connection and close it.

    :param conn: The connection.
    :param callers: The users answered, by uid.
    :param sbx: The sbx work.
    :param say: Where the request and its outcome are logged.
    :param per_caller: Each caller's open connections, or ``None`` for
        no cap.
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
        if per_caller is not None and not per_caller.take(uid):
            _refuse(
                conn,
                f'{caller.user} already has {MAX_PER_CALLER} requests '
                f'open; try again',
                say,
            )
            return
        try:
            _answer(conn, caller, sbx, say)
        finally:
            if per_caller is not None:
                per_caller.give(uid)


def _answer(
    conn: socket.socket,
    caller: Caller,
    sbx: Sbx,
    say: Callable[[str], None],
) -> None:
    """
    Read a known caller's request, do it, and reply.

    :param conn: The connection.
    :param caller: Who is calling.
    :param sbx: The sbx work.
    :param say: Where the request and its outcome are logged.
    """
    try:
        line, rest = _read_line(conn)
        request = read_request(line)
    except ProtocolError as exc:
        _refuse(conn, f'{caller.user}: {exc}', say)
        return
    reply = answer(request, caller, sbx, Upload(conn, rest))
    outcome = 'ok' if reply.ok else f'failed: {reply.error}'
    if reply.shared is not None:
        # What the service gave another user access to is on record.
        outcome += f', {reply.shared} shared'
    say(f'[sbx-service] {caller.user} {_what(request)}: {outcome}')
    _send(conn, reply, say)


def _what(request: AnyRequest) -> str:
    """:returns: The call, and the sandbox it makes or reads, if any."""
    if isinstance(request, CheckEgress | BuildImage | RunGate):
        return f'{request.call} {request.sandbox}'
    if isinstance(request, ReadVm):
        return f'{request.call} {request.what} {request.sandbox}'
    if isinstance(request, AskHost):
        return f'{request.call} {request.what}'
    if isinstance(request, ShareTree):
        return f'{request.call} {request.path}'
    return request.call


def _read_line(conn: socket.socket) -> tuple[bytes, bytes]:
    """
    The caller's one request line.

    :param conn: The connection.
    :returns: The line, without its newline, and what was read past
        it: the start of what the request carries, if anything.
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
    line, rest = data.split(b'\n', 1)
    if len(line) > MAX_REQUEST:
        raise ProtocolError('the request is too long')
    return line, rest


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
