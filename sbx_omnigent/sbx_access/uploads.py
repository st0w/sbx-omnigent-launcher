"""
The bytes a caller sends the sbx service after its request line.

Only the verify gate's request is followed by any: the branch, as a
tar. The service writes them to a file of its own as they are, and
never unpacks them: the tar is opened only inside the gate's VM.
"""

from __future__ import annotations

import os
import socket
from typing import BinaryIO

#: Bytes read from the caller at a time.
_CHUNK = 1024 * 1024


class UploadError(Exception):
    """The caller's bytes did not all arrive."""


class Upload:
    """
    What follows a request line on its connection.

    :param conn: The caller's connection.
    :param head: Bytes already read past the request line.
    """

    def __init__(self, conn: socket.socket, head: bytes) -> None:
        self._conn = conn
        self._head = head

    def save(self, path: str, size: int) -> None:
        """
        Write exactly *size* bytes to a new file at *path*.

        The file is made readable by all, so whoever copies it into a
        VM can; its folder keeps it private on the host.

        :param path: Where; nothing may be there yet.
        :param size: How many bytes the caller said it would send.
        :raises UploadError: If fewer arrive, or they stop arriving.
        :raises OSError: If the file cannot be written.
        """
        fd = os.open(
            path,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
            | os.O_CLOEXEC,
            0o600,
        )
        os.fchmod(fd, 0o644)
        with os.fdopen(fd, 'wb') as out:
            first, self._head = self._head[:size], b''
            out.write(first)
            self._receive(out, size - len(first), size)

    def _receive(self, out: BinaryIO, left: int, size: int) -> None:
        """
        Copy *left* more bytes from the caller into *out*.

        :param out: The open file.
        :param left: Bytes still to come.
        :param size: All the bytes, for the message.
        :raises UploadError: If they do not all arrive.
        """
        while left > 0:
            try:
                chunk = self._conn.recv(min(_CHUNK, left))
            except TimeoutError as exc:
                raise UploadError(
                    f'the branch stopped arriving after '
                    f'{size - left} of {size} bytes'
                ) from exc
            if not chunk:
                raise UploadError(
                    f'the branch ended after {size - left} of {size} '
                    'bytes'
                )
            out.write(chunk)
            left -= len(chunk)
