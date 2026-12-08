"""What the sbx service and its callers say to each other."""

from __future__ import annotations

import unittest

from sbx_omnigent.sbx_access.protocol import (
    ListSandboxes,
    Probe,
    ProtocolError,
    Reply,
    read_reply,
    read_request,
    write_reply,
    write_request,
)


class TestReadingARequest(unittest.TestCase):
    def refused(self, line: bytes) -> str:
        with self.assertRaises(ProtocolError) as caught:
            read_request(line)
        return str(caught.exception)

    def test_a_probe(self) -> None:
        self.assertEqual(
            read_request(b'{"call": "probe"}'), Probe(call='probe')
        )

    def test_a_listing(self) -> None:
        self.assertEqual(
            read_request(b'{"call": "list"}'), ListSandboxes(call='list')
        )

    def test_what_a_caller_writes_is_what_the_service_reads(self) -> None:
        for request in (Probe(call='probe'), ListSandboxes(call='list')):
            with self.subTest(request=request):
                line = write_request(request)
                self.assertTrue(line.endswith(b'\n'))
                self.assertEqual(read_request(line.rstrip(b'\n')), request)

    def test_not_json(self) -> None:
        self.assertIn('not JSON', self.refused(b'probe'))

    def test_not_an_object(self) -> None:
        for line in (b'[]', b'"probe"', b'1', b'null'):
            with self.subTest(line=line):
                self.assertIn('not a JSON object', self.refused(line))

    def test_no_call(self) -> None:
        self.assertIn('names no call', self.refused(b'{}'))

    def test_an_unknown_call(self) -> None:
        self.assertIn("no call 'rm'", self.refused(b'{"call": "rm"}'))

    def test_a_call_of_the_wrong_type(self) -> None:
        self.assertIn('no call', self.refused(b'{"call": 1}'))

    def test_an_unknown_key(self) -> None:
        line = b'{"call": "probe", "argv": ["sbx", "rm"]}'
        self.assertIn("unknown key 'argv'", self.refused(line))


class TestReadingAReply(unittest.TestCase):
    def test_what_the_service_writes_is_what_a_caller_reads(self) -> None:
        for reply in (
            Reply(ok=True),
            Reply(ok=True, sandboxes=('a', 'b')),
            Reply(ok=False, error='no'),
        ):
            with self.subTest(reply=reply):
                line = write_reply(reply)
                self.assertEqual(read_reply(line.rstrip(b'\n')), reply)

    def test_unknown_keys_are_ignored(self) -> None:
        self.assertEqual(
            read_reply(b'{"ok": true, "later": 1}'), Reply(ok=True)
        )

    def test_a_malformed_reply_is_refused(self) -> None:
        for line in (b'', b'nope', b'{}', b'{"ok": "yes"}',
                     b'{"ok": true, "sandboxes": [1]}'):
            with self.subTest(line=line), self.assertRaises(ProtocolError):
                read_reply(line)


if __name__ == '__main__':
    unittest.main()
