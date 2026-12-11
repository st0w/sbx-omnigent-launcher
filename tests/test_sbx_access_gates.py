"""The sbx service running the verify gate for a runner."""

from __future__ import annotations

import os
import shutil
import socket
import tempfile
import unittest

from sbx_omnigent import egress, verify
from sbx_omnigent.sbx_access.calls import Sbx, answer
from sbx_omnigent.sbx_access.config import Caller
from sbx_omnigent.sbx_access.gate_protocol import MAX_FULL_OUTPUT, RunGate
from sbx_omnigent.sbx_access.gates import result_of
from sbx_omnigent.sbx_access.protocol import Reply
from sbx_omnigent.sbx_access.uploads import Upload
from sbx_omnigent.vm_budget.record import BudgetError
from tests.support.sbx_vms import FakeVms

_ALPHA = Caller('run-alpha', 5001, 'alpha', '/srv/runs/alpha')
_BOX = 'verify-alpha-app-r1-build-verify-3fa2c1'
_BRANCH = b'a tar, as far as the service knows' * 100


def _gate(sandbox: str = _BOX, size: int = len(_BRANCH)) -> RunGate:
    return RunGate(
        call='gate', sandbox=sandbox, image='img:1', script='make test',
        demo_script='./demo', cpus=4, memory='8g', user='gate',
        timeout_s=900.0, size=size,
    )


class _Case(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = FakeVms()
        scratch = tempfile.mkdtemp(prefix='sbx-gates-')
        self.addCleanup(shutil.rmtree, scratch, True)
        self.scratch = scratch
        ours, theirs = socket.socketpair()
        self.addCleanup(ours.close)
        self.addCleanup(theirs.close)
        self.caller_end = theirs
        self.service_end = ours
        ours.settimeout(2)

    def send(self, data: bytes, *, then_close: bool = True) -> None:
        self.caller_end.sendall(data)
        if then_close:
            self.caller_end.shutdown(socket.SHUT_WR)

    def ask(
        self, request: RunGate, *, head: bytes = b'', upload: bool = True
    ) -> Reply:
        return answer(
            request, _ALPHA, Sbx(vms=self.fake.vms(self.scratch)),
            Upload(self.service_end, head) if upload else None,
        )


class TestTheGatesSandbox(_Case):
    def test_another_projects_name_is_refused_unread(self) -> None:
        self.send(_BRANCH)
        reply = self.ask(_gate('verify-beta-app-r1-x-3fa2c1'))
        self.assertFalse(reply.ok)
        self.assertIn('verify-alpha-', reply.error or '')
        self.assertEqual((self.fake.claimed, self.fake.gates), ([], []))

    def test_a_name_of_another_kind_is_refused(self) -> None:
        reply = self.ask(_gate('egress-check-alpha-r1-3fa2c1'))
        self.assertFalse(reply.ok)
        self.assertEqual(self.fake.claimed, [])

    def test_no_room_set_aside_is_refused_before_the_branch(self) -> None:
        self.fake.budget_error = BudgetError('no room was set aside')
        self.send(_BRANCH)
        reply = self.ask(_gate())
        self.assertEqual(reply, Reply(ok=False, error='no room was set aside'))
        self.assertEqual(self.fake.gates, [])
        self.assertEqual(os.listdir(self.scratch), [])

    def test_it_is_charged_to_the_callers_claim_while_it_runs(self) -> None:
        self.send(_BRANCH)
        self.ask(_gate())
        self.assertEqual(self.fake.claimed, [(5001, _BOX, '8g')])
        self.assertEqual(self.fake.charged_while_gating, [1])

    def test_a_request_with_no_branch_is_refused(self) -> None:
        reply = self.ask(_gate(), upload=False)
        self.assertEqual(
            reply, Reply(ok=False, error='the gate request carried no branch')
        )


class TestTheBranch(_Case):
    def test_the_gate_gets_exactly_the_bytes_sent(self) -> None:
        self.send(_BRANCH[10:] + b'and nothing after')
        self.ask(_gate(), head=_BRANCH[:10])
        self.assertEqual(self.fake.gates[0]['archive'], _BRANCH)

    def test_it_is_never_unpacked_on_the_host(self) -> None:
        self.send(_BRANCH)
        self.ask(_gate())
        self.assertEqual(self.fake.gates[0]['beside'], ['branch.tar'])

    def test_it_is_readable_for_the_copy_into_the_vm(self) -> None:
        self.send(_BRANCH)
        self.ask(_gate())
        self.assertEqual(self.fake.gates[0]['mode'], 0o644)

    def test_its_folder_is_private_and_removed_after(self) -> None:
        self.send(_BRANCH)
        self.ask(_gate())
        folder = os.path.dirname(str(self.fake.gates[0]['path']))
        self.assertEqual(os.path.dirname(folder), self.scratch)
        self.assertFalse(os.path.exists(folder))

    def test_a_branch_cut_short_is_refused_before_the_gate(self) -> None:
        self.send(_BRANCH[:50])
        reply = self.ask(_gate())
        self.assertFalse(reply.ok)
        self.assertIn('ended after 50 of', reply.error or '')
        self.assertEqual(self.fake.gates, [])
        self.assertEqual(os.listdir(self.scratch), [])

    def test_a_branch_that_stops_arriving_is_refused(self) -> None:
        self.service_end.settimeout(0.05)
        self.send(_BRANCH[:50], then_close=False)
        reply = self.ask(_gate())
        self.assertIn('stopped arriving after 50 of', reply.error or '')


class TestWhatTheGateGets(_Case):
    def test_the_operators_allowlist(self) -> None:
        self.fake.allow = ('crates.io',)
        self.send(_BRANCH)
        self.ask(_gate())
        self.assertEqual(self.fake.gates[0]['egress'], ('crates.io',))

    def test_an_unreadable_allowlist_is_refused(self) -> None:
        self.fake.policy_error = egress.PolicyError('no allowlist')
        reply = self.ask(_gate())
        self.assertEqual(reply, Reply(ok=False, error='no allowlist'))

    def test_the_request_as_asked(self) -> None:
        self.send(_BRANCH)
        self.ask(_gate())
        got = {
            key: self.fake.gates[0][key] for key in (
                'name', 'script', 'demo_script', 'image', 'timeout_s',
                'cpus', 'memory', 'user',
            )
        }
        self.assertEqual(got, {
            'name': _BOX, 'script': 'make test', 'demo_script': './demo',
            'image': 'img:1', 'timeout_s': 900.0, 'cpus': 4,
            'memory': '8g', 'user': 'gate',
        })

    def test_a_gate_that_cannot_run_says_why(self) -> None:
        self.fake.gate_error = verify.VerifyError('prologue failed')
        self.send(_BRANCH)
        reply = self.ask(_gate())
        self.assertEqual(reply, Reply(ok=False, error='prologue failed'))

    def test_what_it_found_comes_back(self) -> None:
        self.send(_BRANCH)
        reply = self.ask(_gate())
        self.assertTrue(reply.ok)
        assert reply.gate is not None
        self.assertEqual(
            (reply.gate.ok, reply.gate.output, reply.gate.steps[0].label),
            (True, 'all green', 'tests'),
        )


class TestTheReply(unittest.TestCase):
    def outcome_with(self, full: str) -> verify.VerifyOutcome:
        return verify.VerifyOutcome(
            ok=False, exit_code=1, output='red', steps=(
                verify.StepOutcome('tests', 'c', 0, 'ok', full_output='ok'),
                verify.StepOutcome('demo', 'd', 1, 'red', full_output=full),
            ),
        )

    def test_each_step_comes_back_in_order(self) -> None:
        result = result_of(self.outcome_with('red'))
        self.assertEqual(
            [(s.label, s.exit_code) for s in result.steps],
            [('tests', 0), ('demo', 1)],
        )

    def test_a_long_whole_output_keeps_its_end(self) -> None:
        full = 'x' * 10 + 'y' * MAX_FULL_OUTPUT
        kept = result_of(self.outcome_with(full)).steps[1].full_output
        self.assertTrue(kept.endswith('y' * MAX_FULL_OUTPUT))
        self.assertTrue(kept.startswith('[the first 10 characters cut]\n'))

    def test_a_short_whole_output_is_kept_whole(self) -> None:
        kept = result_of(self.outcome_with('red\n')).steps[1].full_output
        self.assertEqual(kept, 'red\n')


if __name__ == '__main__':
    unittest.main()
