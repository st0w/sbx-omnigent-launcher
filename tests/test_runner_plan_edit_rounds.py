"""After a dispute, the plan changes by the edits the human approved.

Every round used to regenerate the whole plan from the planner's memory
of the conversation, so any passage could change or drop out unseen.

Run: python -m unittest tests.test_runner_plan_edit_rounds
"""

from __future__ import annotations

import unittest

from sbx_omnigent.runner.prompts.checks import _APPROVED_AS_IS
from sbx_omnigent.runner.prompts.plans import EDIT_FORMAT
from tests.support.plan_gate import CHECK, GateTest

#: The approved edit that renames the table in the stored plan.
_RENAME = (
    'Here is the agreed fix:\n~~~~\n<<<<<<< FIND\nTABLE ports\n=======\n'
    'TABLE port_ranges\n>>>>>>> REPLACE\n~~~~\nReply APPROVED.'
)

#: An edit whose old text is not in the plan.
_MISSING = (
    '<<<<<<< FIND\nTABLE portz\n=======\nTABLE port_ranges\n'
    '>>>>>>> REPLACE'
)


class _EditRoundTest(GateTest):
    def setUp(self) -> None:
        super().setUp()
        self.with_checks(CHECK)
        self.renamed = self.plan.replace('TABLE ports', 'TABLE port_ranges')


class TestApprovedEdits(_EditRoundTest):
    def setUp(self) -> None:
        super().setUp()
        self.decisions((self.plan, 'APPROVED'), (_RENAME, 'APPROVED'))
        self.check_rounds = [{'plan-check': ('wrong table',)},
                             {'plan-check': ()}]
        self.result = self.approve()

    def test_make_the_next_version_with_nothing_else_changed(self) -> None:
        self.assertEqual(self.result, self.renamed)

    def test_need_no_rewrite_and_no_second_approval(self) -> None:
        self.assertEqual(len(self.told), 1)  # the dispute report only
        self.assertEqual(self.source.wait.call_count, 2)

    def test_the_result_is_checked_with_the_diff(self) -> None:
        plan, note = self.checked[1]
        self.assertEqual(plan, self.renamed)
        self.assertIn('-TABLE ports\n+TABLE port_ranges', note)

    def test_are_shown_as_applied(self) -> None:
        self.assertIn(
            'Plan version 2: +1 / -1 lines from version 1', self.headlines()
        )

    def test_every_version_is_kept_for_the_record(self) -> None:
        self.assertEqual(
            [(v.number, v.source)
             for v in self.last_gate.history['plan']],
            [(1, 'approved'), (2, 'edited')],
        )

    def test_the_planner_was_given_the_version_and_the_format(self) -> None:
        told = self.told[0]
        self.assertIn('as edits to version 1', told)
        self.assertIn(EDIT_FORMAT, told)
        self.assertIn(
            f'--- Version 1 of the plan, as it stands ---\n{self.plan}\n'
            f'--- End of version 1 ---', told,
        )


class TestEditsThatDoNotMatch(_EditRoundTest):
    def setUp(self) -> None:
        super().setUp()
        self.decisions(
            (self.plan, 'APPROVED'), (_MISSING, 'APPROVED'),
            (_RENAME, 'APPROVED'),
        )
        self.check_rounds = [{'plan-check': ('wrong table',)},
                             {'plan-check': ()}]
        self.result = self.approve()

    def test_change_nothing_and_are_never_guessed(self) -> None:
        # The refused round made no version: the next one is 2.
        self.assertEqual(self.result, self.renamed)
        self.assertNotIn('Plan version 3', ' '.join(self.headlines()))
        self.assertEqual(self.checks.run_plan_check.call_count, 2)

    def test_go_back_to_the_planner_with_the_reason(self) -> None:
        told = self.told[1]
        self.assertIn('could not be applied to version 1', told)
        self.assertIn("'TABLE portz'", told)

    def test_the_human_is_told_nothing_changed(self) -> None:
        self.assertTrue(any(
            h.startswith('Nothing changed: 1 edit(s) did not match version 1')
            for h in self.headlines()
        ))


class TestEditsAndTheOtherReplies(_EditRoundTest):
    def test_as_is_applies_them_without_a_check(self) -> None:
        self.decisions((self.plan, 'APPROVED'), (_RENAME, _APPROVED_AS_IS))
        self.check_rounds = [{'plan-check': ('wrong table',)}]
        self.assertEqual(self.approve(), self.renamed)
        self.assertEqual(self.checks.run_plan_check.call_count, 1)

    def test_before_any_version_they_are_not_read_as_edits(self) -> None:
        # Nothing to edit yet: the message is not a plan, so it is
        # written out, and that rewrite is approved.
        self.with_checks()
        self.decisions((_RENAME, 'APPROVED'), (self.rewrite, 'APPROVED'))
        self.assertEqual(self.approve(), self.rewrite)
        self.assertEqual(len(self.told), 1)  # the rewrite turn

    def test_a_whole_revised_plan_is_still_taken_as_written(self) -> None:
        self.decisions((self.plan, 'APPROVED'), (self.rewrite, 'APPROVED'))
        self.check_rounds = [{'plan-check': ('wrong table',)},
                             {'plan-check': ()}]
        self.assertEqual(self.approve(), self.rewrite)


if __name__ == '__main__':
    unittest.main()
