"""The sbx service, listening on a real Unix socket for a test."""

from __future__ import annotations

import socket
import threading
import unittest
from collections.abc import Callable, Mapping
from unittest import mock

from sbx_omnigent.sbx_access import service
from sbx_omnigent.sbx_access.calls import Sbx
from sbx_omnigent.sbx_access.config import Caller


def serve_in_thread(
    test: unittest.TestCase,
    path: str,
    callers: Mapping[int, Caller],
    *,
    sbx: Sbx,
    say: Callable[[str], None],
) -> None:
    """
    Serve *path* until the test ends.

    :param test: The test, which stops the service in its cleanup.
    :param path: Where the socket is bound.
    :param callers: The users answered, by uid.
    :param sbx: The sbx work.
    :param say: Where the service logs.
    """
    quick = mock.patch.object(service, '_ACCEPT_POLL_S', 0.02)
    quick.start()
    test.addCleanup(quick.stop)
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    test.addCleanup(listener.close)
    listener.bind(path)
    listener.listen()
    stop = threading.Event()
    thread = threading.Thread(
        target=service.serve,
        args=(listener, callers),
        kwargs={'sbx': sbx, 'say': say, 'stop': stop},
        daemon=True,
    )
    thread.start()
    test.addCleanup(thread.join, 5)
    test.addCleanup(stop.set)
