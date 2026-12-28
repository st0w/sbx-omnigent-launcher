"""A resume takes a plan settled in an earlier attempt to its approval.

Run: python -m unittest tests.test_runner_plan_restored
"""

from __future__ import annotations

import unittest
from unittest import mock

from sbx_omnigent.runner.plan_approval.approved import ChangesAsked
from sbx_omnigent.runner.plan_approval.restored import (
    Settled,
    SettledPlan,
    settled_version,
)
from sbx_omnigent.runner.plan_approval.versions import PlanVersion
from sbx_omnigent.runner.prompts.checks import (
    _APPROVED_AS_IS,
    _CHECK_DISPUTED,
    _CHECK_VERDICT,
)
from sbx_omnigent.runner.prompts.plans import github_changes_instruction
from sbx_omnigent.runner.records.reviews import ReviewRecord
from tests.support.plan_gate import CHECK, PLAN, PROPOSAL, GateTest

_V1 = PlanVersion(number=1, text='# Plan\n\nversion one\n', source='approved')
_V2 = PlanVersion(number=2, text='# Plan\n\nversion two\n', source='edited')


def _round(
    text: str, verdict: str = _CHECK_VERDICT, check: str = 'plan-check'
) -> ReviewRecord:
    """:returns: A check's round, whose turn carried *text*."""
    return ReviewRecord(
        chunk=None, stage=check, reviewer='checker', round_no=1,
        verdict=verdict,
        turns=(('user', f'Check this plan:\n{text}\nVersion note.'),
               ('assistant', 'CHECK COMPLETE')),
    )


class TestARecordedSettlement(unittest.TestCase):
    def test_the_recorded_version_is_settled(self) -> None:
        found = settled_version(
            (_V1, _V2), SettledPlan(number=1), checks=(), reviews=(),
        )
        self.assertEqual(found, Settled(_V1, (), 'recorded'))

    def test_its_accepted_disputes_come_with_it(self) -> None:
        mark = SettledPlan(number=2, accepted=(('plan-check', 'wrong'),))
        found = settled_version((_V1, _V2), mark, checks=(), reviews=())
        assert found is not None
        self.assertEqual(found.accepted, (('plan-check', 'wrong'),))

    def test_a_version_the_history_lacks_is_none(self) -> None:
        self.assertIsNone(settled_version(
            (_V1,), SettledPlan(number=2), checks=(), reviews=(),
        ))


class TestAProofFromTheChecks(unittest.TestCase):
    """Runs from before the record: the check's turn is the proof."""

    def settled(
        self, reviews: tuple[ReviewRecord, ...],
        checks: tuple[str, ...] = ('plan-check',),
        versions: tuple[PlanVersion, ...] = (_V1, _V2),
    ) -> Settled | None:
        return settled_version(
            versions, None, checks=checks, reviews=reviews,
        )

    def test_a_clean_last_round_of_the_exact_text_settles_it(self) -> None:
        found = self.settled((_round(_V1.text, _CHECK_DISPUTED),
                              _round(_V2.text)))
        self.assertEqual(found, Settled(_V2, (), 'checked'))

    def test_a_disputed_last_round_settles_nothing(self) -> None:
        self.assertIsNone(self.settled((
            _round(_V2.text), _round(_V2.text, _CHECK_DISPUTED),
        )))

    def test_a_text_one_character_off_settles_nothing(self) -> None:
        self.assertIsNone(self.settled((_round(_V2.text[:-2] + '!\n'),)))

    def test_an_older_versions_clean_round_settles_nothing(self) -> None:
        self.assertIsNone(self.settled((_round(_V1.text),)))

    def test_a_check_that_never_ran_settles_nothing(self) -> None:
        self.assertIsNone(self.settled(()))

    def test_every_check_must_pass_it(self) -> None:
        self.assertIsNone(self.settled(
            (_round(_V2.text),), checks=('plan-check', 'plan-check-b'),
        ))

    def test_another_checks_rounds_do_not_count(self) -> None:
        self.assertIsNone(self.settled(
            (_round(_V2.text, check='m1-plan-check'),),
        ))

    def test_no_checks_proves_nothing(self) -> None:
        self.assertIsNone(self.settled((_round(_V2.text),), checks=()))

    def test_no_versions_is_none(self) -> None:
        self.assertIsNone(self.settled((_round(_V2.text),), versions=()))


class _GateTest(GateTest):
    def setUp(self) -> None:
        super().setUp()
        self.ctx.config.plan_artifact = 'docs/plans/app.md'
        self.ctx.config.subtasks = []
        self.final_gate = mock.Mock()
        self.final_gate.approve.side_effect = self._gate
        #: What the gate answers, call by call: ``None`` approves.
        self.answers: list[str | None] = [None]
        #: The settled version recorded, each time the gate was called.
        self.marked: list[SettledPlan | None] = []

    def _gate(self, *args: object, **kwargs: object) -> object:
        self.events.append('gate')
        self.marked.append(self.last_gate.settled.get('plan'))
        asked = self.answers.pop(0)
        if asked is None:
            return mock.Mock(name='approved')
        return ChangesAsked(asked)


class TestTheSettlementIsRecorded(_GateTest):
    def test_the_version_is_recorded_before_the_gate(self) -> None:
        self.approve()
        self.assertEqual(self.marked, [SettledPlan(number=1)])

    def test_the_state_is_saved_before_the_gate(self) -> None:
        self.approve()
        self.assertEqual(self.events[-2:], ['save', 'gate'])

    def test_disputes_accepted_as_is_are_recorded(self) -> None:
        self.with_checks(CHECK)
        self.decisions((self.plan, 'APPROVED'), (PROPOSAL, _APPROVED_AS_IS))
        self.check_rounds = [{'plan-check': ('wrong table',)}]
        self.approve()
        assert self.marked[0] is not None
        self.assertEqual(
            self.marked[0].accepted, (('plan-check', 'wrong table'),),
        )

    def test_changes_asked_at_the_gate_record_the_next_version(self) -> None:
        self.answers = ['Split section 2.', None]
        self.decisions((self.plan, 'APPROVED'), (self.rewrite, 'APPROVED'))
        self.approve()
        self.assertEqual(
            self.marked, [SettledPlan(number=1), SettledPlan(number=2)],
        )


class TestAResumeAtTheGate(_GateTest):
    def setUp(self) -> None:
        super().setUp()
        self.v1 = PlanVersion(number=1, text=self.plan, source='approved')

    def resume(self, *, history: tuple[PlanVersion, ...] = ()) -> str:
        self.last_gate = self.gate()
        self.last_gate.history['plan'] = history or (self.v1,)
        return self.last_gate.await_approval(
            's-plan', PLAN, settled=Settled(self.v1, (), 'checked'),
        )

    def test_the_settled_version_goes_to_the_gate(self) -> None:
        self.resume()
        self.assertEqual(self.final_gate.approve.call_args.args[3], self.plan)

    def test_its_plan_is_returned_once_approved(self) -> None:
        self.assertEqual(self.resume(), self.plan)

    def test_nothing_is_planned_or_approved_in_the_session(self) -> None:
        self.resume()
        self.driver.drive.assert_not_called()
        self.source.wait.assert_not_called()

    def test_the_session_is_told_it_was_restored(self) -> None:
        self.resume()
        self.assertIn('settled in an earlier attempt', self.headlines()[0])

    def test_changes_asked_go_to_the_planner_with_the_plan(self) -> None:
        self.answers = ['Split section 2.', None]
        self.decisions((self.rewrite, 'APPROVED'))
        self.resume()
        self.assertEqual(
            self.told[0],
            github_changes_instruction('Split section 2.', 1, self.plan),
        )

    def test_the_versions_number_on_from_the_saved_ones(self) -> None:
        self.answers = ['Split section 2.', None]
        self.decisions((self.rewrite, 'APPROVED'))
        self.resume()
        self.assertEqual(
            [v.number for v in self.last_gate.history['plan']], [1, 2],
        )

    def test_without_a_gate_the_plan_is_final_at_once(self) -> None:
        self.final_gate = None
        self.assertEqual(self.resume(), self.plan)
        self.driver.drive.assert_not_called()


class TestWhatARunRestores(_GateTest):
    def test_a_recorded_settlement_is_found(self) -> None:
        gate = self.gate()
        v1 = PlanVersion(number=1, text=self.plan, source='approved')
        gate.history['plan'] = (v1,)
        gate.settled['plan'] = SettledPlan(number=1)
        self.assertEqual(gate.restored(PLAN), Settled(v1, (), 'recorded'))

    def test_the_checks_rounds_prove_an_older_runs_plan(self) -> None:
        self.with_checks(CHECK)
        gate = self.gate()
        v1 = PlanVersion(number=1, text=self.plan, source='approved')
        gate.history['plan'] = (v1,)
        self.reviews.append(_round(self.plan))
        self.assertEqual(gate.restored(PLAN), Settled(v1, (), 'checked'))

    def test_nothing_saved_restores_nothing(self) -> None:
        self.assertIsNone(self.gate().restored(PLAN))


if __name__ == '__main__':
    unittest.main()
