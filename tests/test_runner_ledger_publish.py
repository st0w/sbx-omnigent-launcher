"""A publish adds to the decisions ledger and never rewrites it.

Run: python -m unittest tests.test_runner_ledger_publish
"""

from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import click

from sbx_omnigent.runner.ledger import DecisionLedger
from sbx_omnigent.runner.records.reviews import ReviewRecord
from tests.support.ledger import SUBTASKS, FakeWorktrees, make_ledger

#: A ledger as people leave it: a hand-written ruling with a nested list
#: and a paragraph, a module from an earlier campaign, a correction
#: above the referrals, and an earlier module's referrals.
_COMMITTED = """\
# Decisions carried forward — mods

Recorded by each module's approved plan as BINDING.

## [m0] contracts and core

- ids are ULIDs

## Human ruling, 2026-09-22

- retention is excluded from the MVP
  - except audit logs, which keep 90 days

That ruling stands until the advisor lands.

## [old1]

- a decision from an earlier campaign

# Raised by review, for a later module

A reviewer noticed these.

**Corrected by human ruling:** these described the losing candidate:

- the cache is unbounded
  - see m0-impl-b only

## Raised in [m0] contracts and core

- pagination belongs to [m1]
"""

#: What [m1]'s publish adds to :data:`_COMMITTED`, and where.
_M1_DECISIONS = (
    '## [m1] storage and schema\n\n- rows are soft-deleted\n\n'
)
_M1_REFERRALS = (
    '\n## Raised in [m1] storage and schema\n\n- exports belong to [m2]\n'
)
_EXPECTED = (
    _COMMITTED.replace(
        '# Raised by review', _M1_DECISIONS + '# Raised by review'
    )
    + _M1_REFERRALS
)

_M1_PLAN = 'DECISIONS FOR LATER MODULES:\n- rows are soft-deleted\n'


def _review(*later: str) -> ReviewRecord:
    return ReviewRecord(
        chunk='m1', stage='m1-review', reviewer='sec', round_no=1,
        verdict='APPROVED', later_increment=later,
    )


class _PublishTest(unittest.TestCase):
    def setUp(self) -> None:
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        self.root = root
        echo = mock.patch.object(click, 'echo')
        self.echo = echo.start()
        self.addCleanup(echo.stop)
        self.wt = FakeWorktrees()

    def m1_run(self, committed: str | None = _COMMITTED) -> DecisionLedger:
        """A run that reads the ledger, then plans and reviews [m1]."""
        ledger = make_ledger(self.root, self.wt)
        if committed is not None:
            self.wt.files[ledger.path] = committed
        ledger.seed_from('/w/r1/m1-plan')
        ledger.record_decisions('m1', _M1_PLAN)
        ledger.record_referrals('m1', [_review('exports belong to [m2]')])
        return ledger

    def published(self) -> str:
        """The one ledger written, which the branch now holds."""
        self.assertEqual(len(self.wt.written), 1)
        _tree, path, doc = self.wt.written[0]
        self.wt.files[path] = doc
        return doc


class TestAPublish(_PublishTest):
    def test_it_only_adds_the_module_s_two_sections(self) -> None:
        self.m1_run().commit('m1-build', SUBTASKS)
        self.assertEqual(self.published(), _EXPECTED)

    def test_everything_already_there_survives_byte_for_byte(self) -> None:
        self.m1_run().commit('m1-build', SUBTASKS)
        doc = self.published()
        for kept in _COMMITTED.split('# Raised by review'):
            self.assertIn(kept, doc)

    def test_it_is_committed_once(self) -> None:
        self.m1_run().commit('m1-build', SUBTASKS)
        self.assertEqual(len(self.wt.commits), 1)


class TestPublishingAgain(_PublishTest):
    def test_the_same_run_changes_nothing(self) -> None:
        ledger = self.m1_run()
        ledger.commit('m1-build', SUBTASKS)
        self.published()
        ledger.commit('m1-build', SUBTASKS)
        self.assertEqual(
            (len(self.wt.written), len(self.wt.commits)), (1, 1)
        )

    def test_a_resume_changes_nothing(self) -> None:
        # A resume after a failed push publishes the module again from
        # a new process, reading the ledger the first attempt wrote.
        self.m1_run().commit('m1-build', SUBTASKS)
        doc = self.published()
        self.m1_run(doc).commit('m1-build', SUBTASKS)
        self.assertEqual(len(self.wt.written), 1)

    def test_a_module_with_a_section_gains_no_second_one(self) -> None:
        ledger = self.m1_run()
        ledger.commit('m1-build', SUBTASKS)
        self.published()
        ledger.record_decisions('m1', 'DECISIONS FOR LATER MODULES:\n- x\n')
        ledger.commit('m1-build', SUBTASKS)
        self.assertEqual(len(self.wt.written), 1)


class TestWhereSectionsGo(_PublishTest):
    def test_without_referrals_yet_the_first_adds_their_heading(
        self,
    ) -> None:
        committed = _COMMITTED[: _COMMITTED.index('# Raised by review')]
        self.m1_run(committed).commit('m1-build', SUBTASKS)
        doc = self.published()
        self.assertTrue(doc.startswith(committed + _M1_DECISIONS))
        self.assertIn('# Raised by review, for a later module', doc)
        self.assertTrue(doc.endswith(_M1_REFERRALS))

    def test_a_ledger_without_a_final_newline_gains_only_one(
        self,
    ) -> None:
        committed = '# Decisions\n\n## [m0] contracts and core\n\n- a'
        ledger = self.m1_run(committed)
        ledger.referrals = []
        ledger.commit('m1-build', SUBTASKS)
        self.assertEqual(
            self.published(), committed + '\n\n' + _M1_DECISIONS[:-1]
        )

    def test_a_module_outside_the_campaign_keeps_its_heading(
        self,
    ) -> None:
        self.m1_run().commit('m1-build', SUBTASKS)
        self.assertIn('\n## [old1]\n', self.published())

    def test_a_new_module_without_a_title_gets_a_bare_heading(
        self,
    ) -> None:
        ledger = self.m1_run()
        ledger.decisions.append(('m9', 'logs are JSON'))
        ledger.commit('m1-build', SUBTASKS)
        self.assertIn('\n## [m9]\n\n- logs are JSON\n', self.published())

    def test_a_new_ledger_holds_every_section(self) -> None:
        self.m1_run(None).commit('m1-build', SUBTASKS)
        doc = self.published()
        self.assertTrue(doc.startswith('# Decisions carried forward — mods'))
        self.assertIn(_M1_DECISIONS, doc)
        self.assertTrue(doc.endswith(_M1_REFERRALS))


class TestAnUnreadableLedger(_PublishTest):
    def test_it_is_left_alone(self) -> None:
        ledger = self.m1_run()
        self.wt.refuse = True
        ledger.commit('m1-build', SUBTASKS)
        self.assertEqual((self.wt.written, self.wt.commits), ([], []))

    def test_the_run_says_so(self) -> None:
        ledger = self.m1_run()
        self.wt.refuse = True
        ledger.commit('m1-build', SUBTASKS)
        said = ' '.join(str(c.args[0]) for c in self.echo.call_args_list)
        self.assertIn('left it as it is', said)


class TestTheNextPlanner(_PublishTest):
    def test_it_sees_every_earlier_module_s_referrals(self) -> None:
        block = self.m1_run().planner_block(SUBTASKS)
        self.assertIn('raised in [m0]\n  - pagination belongs to [m1]', block)
        self.assertIn('raised in [m1]\n  - exports belong to [m2]', block)

    def test_a_referral_read_back_is_still_not_a_decision(self) -> None:
        ledger = self.m1_run()
        self.assertNotIn(
            'pagination belongs to [m1]',
            [text for _m, text in ledger.decisions],
        )


if __name__ == '__main__':
    unittest.main()
