"""The sbx service making VMs for its callers: the egress check."""

from __future__ import annotations

import unittest

from sbx_omnigent import egress
from sbx_omnigent.sbx_access.calls import Sbx, answer
from sbx_omnigent.sbx_access.config import Caller
from sbx_omnigent.sbx_access.protocol import (
    CheckEgress,
    Reply,
    Verdict,
    WhoAmI,
)
from sbx_omnigent.vm_budget.record import BudgetError
from tests.support.sbx_vms import FakeVms

_ALPHA = Caller('run-alpha', 5001, 'alpha', '/srv/runs/alpha')
_BOX = 'egress-check-alpha-run-1-3fa2c1'


def _check(sandbox: str = _BOX) -> CheckEgress:
    return CheckEgress(
        call='check-egress',
        sandbox=sandbox,
        image='ghcr.io/example/host:v1',
        hosts=('a.example', 'b.example'),
    )


class _Case(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = FakeVms()

    def ask(self, request: CheckEgress | WhoAmI) -> Reply:
        return answer(request, _ALPHA, Sbx(vms=self.fake.vms()))


class TestWhoAmI(_Case):
    def test_the_callers_project(self) -> None:
        self.assertEqual(
            self.ask(WhoAmI(call='caller')), Reply(ok=True, project='alpha')
        )


class TestAnEgressCheck(_Case):
    def test_a_verdict_per_host(self) -> None:
        self.fake.denied = frozenset({'b.example'})
        self.assertEqual(self.ask(_check()).verdicts, (
            Verdict(host='a.example', allowed=True, reason=''),
            Verdict(host='b.example', allowed=False, reason='denied'),
        ))

    def test_it_runs_in_the_named_sandbox_from_the_image(self) -> None:
        self.ask(_check())
        ((name, hosts, _allow, image),) = self.fake.checked
        self.assertEqual(
            (name, hosts, image),
            (_BOX, ('a.example', 'b.example'), 'ghcr.io/example/host:v1'),
        )

    def test_the_operators_allowlist_scopes_it(self) -> None:
        self.fake.allow = ('pypi.org', 'deb.debian.org:80')
        self.ask(_check())
        self.assertEqual(
            self.fake.checked[0][2], ('pypi.org', 'deb.debian.org:80')
        )

    def test_it_is_charged_to_the_callers_claim(self) -> None:
        self.ask(_check())
        self.assertEqual(
            self.fake.claimed, [(5001, _BOX, egress.CHECK_MEMORY)]
        )

    def test_the_vm_is_up_only_while_charged(self) -> None:
        self.ask(_check())
        self.assertEqual((self.fake.charged_while_checking, self.fake.open),
                         ([1], 0))


class TestRefusals(_Case):
    """Each refusal comes before sbx is asked for anything."""

    def test_another_projects_name_is_refused(self) -> None:
        reply = self.ask(_check('egress-check-beta-run-1-3fa2c1'))
        self.assertIn('not a name', reply.error or '')
        self.assertEqual((self.fake.claimed, self.fake.checked), ([], []))

    def test_another_kinds_name_is_refused(self) -> None:
        # e.g. one of the server's own session VMs.
        reply = self.ask(_check('omni-alpha-session-3fa2c1'))
        self.assertFalse(reply.ok)
        self.assertEqual(self.fake.checked, [])

    def test_no_room_set_aside_is_refused(self) -> None:
        self.fake.budget_error = BudgetError('no room was set aside')
        reply = self.ask(_check())
        self.assertEqual(reply, Reply(ok=False, error='no room was set aside'))
        self.assertEqual(self.fake.checked, [])

    def test_no_published_allowlist_is_refused(self) -> None:
        self.fake.policy_error = egress.PolicyError('restart the server')
        reply = self.ask(_check())
        self.assertEqual(reply.error, 'restart the server')
        self.assertEqual((self.fake.claimed, self.fake.checked), ([], []))

    def test_a_check_sbx_could_not_run_carries_why(self) -> None:
        self.fake.check_error = egress.EgressCheckError('daemon stuck')
        self.assertEqual(self.ask(_check()).error, 'daemon stuck')


if __name__ == '__main__':
    unittest.main()
