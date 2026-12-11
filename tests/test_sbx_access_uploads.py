"""What a caller sends the sbx service after its request line."""

from __future__ import annotations

import os
import shutil
import socket
import tempfile
import threading
import unittest

from sbx_omnigent.sbx_access.uploads import Upload, UploadError


class _Case(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.mkdtemp(prefix='sbx-uploads-')
        self.addCleanup(shutil.rmtree, folder, True)
        self.path = os.path.join(folder, 'branch.tar')
        ours, theirs = socket.socketpair()
        self.addCleanup(ours.close)
        self.addCleanup(theirs.close)
        ours.settimeout(2)
        self.conn = ours
        self.caller = theirs

    def save(self, sent: bytes, size: int, head: bytes = b'') -> bytes:
        self.caller.sendall(sent)
        self.caller.shutdown(socket.SHUT_WR)
        Upload(self.conn, head).save(self.path, size)
        with open(self.path, 'rb') as handle:
            return handle.read()


class TestSaving(_Case):
    def test_the_bytes_read_with_the_line_come_first(self) -> None:
        self.assertEqual(self.save(b'cdef', 6, head=b'ab'), b'abcdef')

    def test_nothing_past_the_size_is_kept(self) -> None:
        self.assertEqual(self.save(b'cdefXYZ', 4, head=b'ab'), b'abcd')

    def test_a_head_longer_than_the_size_is_cut(self) -> None:
        self.assertEqual(self.save(b'', 2, head=b'abcd'), b'ab')

    def test_a_large_upload_arrives_whole(self) -> None:
        data = os.urandom(3 * 1024 * 1024 + 7)
        sender = threading.Thread(
            target=self.caller.sendall, args=(data,), daemon=True
        )
        sender.start()
        Upload(self.conn, b'').save(self.path, len(data))
        sender.join(5)
        with open(self.path, 'rb') as handle:
            self.assertEqual(handle.read(), data)

    def test_the_file_is_readable_by_all(self) -> None:
        self.save(b'ab', 2)
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o644)


class TestRefusing(_Case):
    def test_too_few_bytes(self) -> None:
        with self.assertRaises(UploadError) as caught:
            self.save(b'abc', 10)
        self.assertIn('ended after 3 of 10 bytes', str(caught.exception))

    def test_bytes_that_stop_arriving(self) -> None:
        self.conn.settimeout(0.05)
        self.caller.sendall(b'abc')
        with self.assertRaises(UploadError) as caught:
            Upload(self.conn, b'').save(self.path, 10)
        self.assertIn('stopped arriving after 3 of 10', str(caught.exception))

    def test_a_file_already_there(self) -> None:
        with open(self.path, 'wb') as handle:
            handle.write(b'old')
        with self.assertRaises(FileExistsError):
            self.save(b'ab', 2)

    def test_a_link_where_the_file_goes(self) -> None:
        os.symlink('/etc/passwd', self.path)
        with self.assertRaises(OSError):
            self.save(b'ab', 2)


if __name__ == '__main__':
    unittest.main()
