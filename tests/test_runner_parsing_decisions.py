"""The decisions ledger: what earlier modules settled for later ones.

Run: python -m unittest tests.test_runner_parsing_decisions
"""

from __future__ import annotations

import unittest

from sbx_omnigent.runner.parsing.decisions import (
    parse_decisions,
    parse_referrals_doc,
)
from tests.support.plans import plan_with_decisions


class TestParseDecisions(unittest.TestCase):
    """A decision reached in one module's session reaches no other
    unless it is lifted out and carried forward."""

    def test_parses_items_in_order(self) -> None:
        text = plan_with_decisions('use ULIDs', 'diff in the DB')
        self.assertEqual(
            parse_decisions(text), ['use ULIDs', 'diff in the DB']
        )

    def test_tolerates_a_decorated_header(self) -> None:
        # Models routinely wrap a requested header in ## or ** —
        # losing the whole block to a stray asterisk would silently
        # drop the decisions it names.
        for head in (
            '## DECISIONS FOR LATER MODULES:',
            '**DECISIONS FOR LATER MODULES:**',
            'decisions for later modules',
        ):
            with self.subTest(head=head):
                self.assertEqual(
                    parse_decisions(plan_with_decisions('x', header=head)),
                    ['x'],
                )

    def test_blank_lines_tolerated_prose_ends_the_block(self) -> None:
        text = (
            'DECISIONS FOR LATER MODULES:\n'
            '- one\n'
            '\n'
            '- two\n'
            'Some closing prose.\n'
            '- not a decision\n'
        )
        self.assertEqual(parse_decisions(text), ['one', 'two'])

    def test_numbered_items_accepted(self) -> None:
        text = 'DECISIONS FOR LATER MODULES:\n1. first\n2) second\n'
        self.assertEqual(parse_decisions(text), ['first', 'second'])

    def test_last_header_wins(self) -> None:
        text = (
            'DECISIONS FOR LATER MODULES:\n- stale\n\nmore prose\n\n'
            'DECISIONS FOR LATER MODULES:\n- current\n'
        )
        self.assertEqual(parse_decisions(text), ['current'])

    def test_absent_or_empty_yields_nothing(self) -> None:
        # A module that settled nothing cross-cutting is the normal
        # case, not a failure.
        self.assertEqual(parse_decisions('just a plan'), [])
        self.assertEqual(parse_decisions(''), [])
        self.assertEqual(parse_decisions(None), [])
        self.assertEqual(
            parse_decisions('DECISIONS FOR LATER MODULES:\n\nprose'), []
        )


_LEDGER = """\
# Decisions carried forward — mods

## [m0] core

- ids are ULIDs

# Raised by review, for a later module

**Corrected by human ruling:** these described the losing candidate:

- the cache is unbounded

## Raised in [m0] core

- pagination belongs to [m1]
  - retention too

## A note a person added

- not a referral

## Raised in [m2]

1. exports are streamed
"""


class TestParseReferralsDoc(unittest.TestCase):
    """A planner sees every module's referrals, not just its run's."""

    def test_reads_each_module_s_referrals_in_order(self) -> None:
        self.assertEqual(parse_referrals_doc(_LEDGER), [
            ('m0', 'pagination belongs to [m1]'),
            ('m0', 'retention too'),
            ('m2', 'exports are streamed'),
        ])

    def test_a_decision_is_never_read_as_a_referral(self) -> None:
        self.assertNotIn(
            ('m0', 'ids are ULIDs'), parse_referrals_doc(_LEDGER)
        )

    def test_a_note_above_every_module_belongs_to_none(self) -> None:
        self.assertNotIn(
            'the cache is unbounded',
            [text for _m, text in parse_referrals_doc(_LEDGER)],
        )

    def test_a_hand_written_section_is_not_a_module_s(self) -> None:
        self.assertNotIn(
            'not a referral',
            [text for _m, text in parse_referrals_doc(_LEDGER)],
        )

    def test_a_ledger_without_referrals_has_none(self) -> None:
        self.assertEqual(
            parse_referrals_doc('## [m0] core\n\n- ids are ULIDs\n'), []
        )

    def test_no_ledger_has_none(self) -> None:
        self.assertEqual(parse_referrals_doc(None), [])
        self.assertEqual(parse_referrals_doc(''), [])


if __name__ == '__main__':
    unittest.main()
