"""A request to read an agent VM, and the reply that carries it."""

from __future__ import annotations

import json
import unittest

from sbx_omnigent.sbx_access.protocol import (
    ProtocolError,
    ReadVm,
    Reply,
    read_reply,
    read_request,
    write_reply,
    write_request,
)


def _line(**fields: object) -> bytes:
    return json.dumps(
        {'call': 'read-vm', 'sandbox': 'managed-ab12', 'what': 'pane'}
        | fields
    ).encode()


class TestAReadRequest(unittest.TestCase):
    def refused(self, line: bytes) -> str:
        with self.assertRaises(ProtocolError) as caught:
            read_request(line)
        return str(caught.exception)

    def test_each_read_it_names(self) -> None:
        for what in ('pane', 'versions', 'auth-failure'):
            with self.subTest(what=what):
                self.assertEqual(
                    read_request(_line(what=what)),
                    ReadVm(call='read-vm', sandbox='managed-ab12', what=what),
                )

    def test_what_a_caller_writes_is_what_the_service_reads(self) -> None:
        asked = ReadVm(call='read-vm', sandbox='managed-ab12', what='versions')
        self.assertEqual(read_request(write_request(asked)[:-1]), asked)

    def test_a_read_the_service_does_not_hold_is_refused(self) -> None:
        for what in ('log', 'shell', 'PANE', None, 1):
            with self.subTest(what=what):
                self.assertIn(
                    "malformed 'what'", self.refused(_line(what=what))
                )

    def test_a_script_is_not_the_callers_to_give(self) -> None:
        for key in ('script', 'command', 'lines'):
            with self.subTest(key=key):
                self.assertIn(
                    f'unknown key {key!r}', self.refused(_line(**{key: 'x'}))
                )

    def test_a_name_sbx_could_read_as_a_flag_is_refused(self) -> None:
        for name in ('--help', '-it', 'a b', 'Managed', '', 'a' * 65):
            with self.subTest(name=name):
                self.assertIn(
                    "malformed 'sandbox'", self.refused(_line(sandbox=name))
                )

    def test_a_missing_read_is_named(self) -> None:
        line = b'{"call": "read-vm", "sandbox": "managed-ab12"}'
        self.assertIn("no 'what'", self.refused(line))


class TestAReadReply(unittest.TestCase):
    def test_a_pane_comes_back_as_sent(self) -> None:
        reply = Reply(ok=True, text='> 1. Yes\n  2. No')
        self.assertEqual(read_reply(write_reply(reply)[:-1]), reply)

    def test_versions_come_back_as_sent(self) -> None:
        reply = Reply(ok=True, versions={'claude': '2.1.325'})
        self.assertEqual(read_reply(write_reply(reply)[:-1]), reply)

    def test_versions_that_are_not_text_are_refused(self) -> None:
        with self.assertRaises(ProtocolError):
            read_reply(b'{"ok": true, "versions": {"claude": 2}}')


if __name__ == '__main__':
    unittest.main()
