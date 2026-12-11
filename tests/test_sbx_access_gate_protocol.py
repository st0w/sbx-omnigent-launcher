"""The verify gate, as a runner and the sbx service say it."""

from __future__ import annotations

import unittest

from sbx_omnigent.sbx_access.gate_protocol import (
    MAX_BRANCH,
    MAX_SCRIPT,
    GateResult,
    GateStep,
    RunGate,
)
from sbx_omnigent.sbx_access.protocol import (
    ProtocolError,
    Reply,
    read_reply,
    read_request,
    write_reply,
    write_request,
)


def _gate(**fields: object) -> RunGate:
    raw: dict[str, object] = {
        'call': 'gate',
        'sandbox': 'verify-alpha-app-r1-b-3fa2c1',
        'image': 'ghcr.io/example/host:v1',
        'script': 'set -e\nmake test\n',
        'demo_script': './demo',
        'cpus': 4,
        'memory': '8g',
        'user': 'gate',
        'timeout_s': 1800.0,
        'size': 10240,
        **fields,
    }
    return RunGate.model_validate(raw)


class TestAGateRequest(unittest.TestCase):
    def test_what_a_caller_writes_is_what_the_service_reads(self) -> None:
        request = _gate()
        line = write_request(request)
        self.assertEqual(read_request(line.rstrip(b'\n')), request)

    def test_the_optional_parts_may_be_left_out(self) -> None:
        request = _gate(demo_script=None, cpus=None, memory=None, user=None)
        self.assertIsNone(request.user)

    def test_what_sbx_could_read_as_a_flag_is_refused(self) -> None:
        for fields in (
            {'sandbox': '-rf'},
            {'image': '--pull'},
            {'memory': '--memory'},
            {'user': '-u'},
            {'user': 'root:root'},
            {'user': '0:0'},
        ):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                _gate(**fields)

    def test_the_programs_are_bounded(self) -> None:
        for fields in (
            {'script': ''},
            {'script': 'x' * (MAX_SCRIPT + 1)},
            {'demo_script': ''},
            {'demo_script': 'x' * (MAX_SCRIPT + 1)},
        ):
            with self.subTest(n=len(str(next(iter(fields.values()))))), \
                    self.assertRaises(ValueError):
                _gate(**fields)

    def test_its_limits_are_bounded(self) -> None:
        for fields in (
            {'timeout_s': 0.0}, {'timeout_s': 86401.0},
            {'cpus': 0}, {'cpus': 257},
            {'size': 0}, {'size': MAX_BRANCH + 1}, {'size': 1.5},
        ):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                _gate(**fields)

    def test_the_allowlist_is_not_the_callers_to_give(self) -> None:
        line = write_request(_gate()).rstrip(b'\n')[:-1] + (
            b',"egress":["*"]}'
        )
        with self.assertRaisesRegex(ProtocolError, "unknown key 'egress'"):
            read_request(line)

    def test_nor_a_folder_to_mount(self) -> None:
        line = write_request(_gate()).rstrip(b'\n')[:-1] + (
            b',"workspace":"/srv/runs/beta"}'
        )
        with self.assertRaises(ProtocolError):
            read_request(line)


class TestAGateReply(unittest.TestCase):
    def _result(self, **fields: object) -> GateResult:
        step = GateStep(
            label='tests', exit_code=1, output='red', full_output='red!',
            timed_out=False,
        )
        raw: dict[str, object] = {
            'ok': False, 'exit_code': 1, 'output': 'red',
            'timed_out': False, 'steps': (step,), **fields,
        }
        return GateResult.model_validate(raw)

    def test_what_the_service_writes_is_what_a_caller_reads(self) -> None:
        reply = Reply(ok=True, gate=self._result())
        self.assertEqual(
            read_reply(write_reply(reply).rstrip(b'\n')), reply
        )

    def test_a_step_the_gate_never_runs_is_refused(self) -> None:
        line = write_reply(Reply(ok=True, gate=self._result())).replace(
            b'"tests"', b'"deploy"'
        )
        with self.assertRaises(ProtocolError):
            read_reply(line.rstrip(b'\n'))

    def test_a_result_needs_a_step_and_at_most_two(self) -> None:
        for steps in ((), (self._result().steps[0],) * 3):
            with self.subTest(n=len(steps)), self.assertRaises(ValueError):
                self._result(steps=steps)


if __name__ == '__main__':
    unittest.main()
