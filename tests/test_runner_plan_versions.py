"""A plan's versions, the diffs between them, and how they are shown.

Run: python -m unittest tests.test_runner_plan_versions
"""

from __future__ import annotations

import unittest

from sbx_omnigent.runner.plan_approval import notices
from sbx_omnigent.runner.plan_approval.versions import (
    PlanVersions,
    diff_size,
    plan_diff,
    same_text,
)
from tests.support.records import plan_version


class TestTheVersions(unittest.TestCase):
    def setUp(self) -> None:
        self.versions = PlanVersions()

    def test_none_before_the_first(self) -> None:
        self.assertIsNone(self.versions.latest)

    def test_each_new_plan_is_numbered_in_turn(self) -> None:
        self.versions.add('a', 'approved')
        second = self.versions.add('b', 'rewritten')
        self.assertEqual((second.number, second.source), (2, 'rewritten'))

    def test_the_text_is_kept_exactly(self) -> None:
        version = self.versions.add('  a\n', 'approved')
        self.assertEqual(version.text, '  a\n')

    def test_the_same_plan_again_is_not_a_new_version(self) -> None:
        first = self.versions.add('a\n', 'approved')
        self.assertIs(self.versions.add(' a ', 'approved'), first)

    def test_the_first_version_has_no_changes(self) -> None:
        self.assertEqual(
            self.versions.changes(self.versions.add('a', 'approved')), ''
        )

    def test_a_later_one_has_its_diff_from_the_one_before(self) -> None:
        self.versions.add('a\nb', 'approved')
        changes = self.versions.changes(self.versions.add('a\nc', 'approved'))
        self.assertIn('-b\n+c', changes)


class TestTheCheckNote(unittest.TestCase):
    def setUp(self) -> None:
        self.versions = PlanVersions()
        self.v1 = self.versions.add('a\nb', 'approved')

    def test_a_first_check(self) -> None:
        note = self.versions.check_note(self.v1)
        self.assertIn('version 1 of the plan (3 characters)', note)
        self.assertIn('the first check of it', note)

    def test_a_recheck_of_the_same_version_says_it_is_unchanged(self) -> None:
        self.versions.checked(self.v1)
        self.assertIn('approved it again unchanged',
                      self.versions.check_note(self.v1))

    def test_a_later_version_carries_the_diff_since_the_last_check(
        self,
    ) -> None:
        self.versions.checked(self.v1)
        self.versions.add('a\nc', 'approved')
        v3 = self.versions.add('a\nc\nd', 'approved')
        note = self.versions.check_note(v3)
        # From the version CHECKED, not merely the one before.
        self.assertIn('--- What changed since version 1 ---', note)
        self.assertIn('-b\n+c\n+d', note)


class TestTheDiff(unittest.TestCase):
    def test_names_both_versions(self) -> None:
        diff = plan_diff(
            plan_version(1, 'a', 'approved'), plan_version(2, 'b', 'approved')
        )
        self.assertTrue(diff.startswith(
            '--- plan version 1\n+++ plan version 2\n'
        ))

    def test_is_empty_for_the_same_text(self) -> None:
        version = plan_version(1, 'a', 'approved')
        self.assertEqual(plan_diff(version, version), '')

    def test_counts_lines_added_and_removed(self) -> None:
        diff = plan_diff(
            plan_version(1, 'a\nb\nc', 'approved'),
            plan_version(2, 'a\nx\ny', 'approved'),
        )
        self.assertEqual(diff_size(diff), (2, 2))


class TestSameText(unittest.TestCase):
    def test_outer_whitespace_does_not_count(self) -> None:
        self.assertTrue(same_text(' plan\n', 'plan'))

    def test_nothing_is_never_the_same(self) -> None:
        for a, b in ((None, None), ('', ''), ('  ', '  '), ('a', None)):
            with self.subTest(a=a, b=b):
                self.assertFalse(same_text(a, b))


class TestTheNotices(unittest.TestCase):
    def test_a_later_version_shows_its_size_and_diff(self) -> None:
        version = plan_version(2, 'a\nc', 'approved')
        headline, details = notices.accepted(
            version, '--- x\n+++ y\n-b\n+c', new=True
        )
        self.assertEqual(
            headline, 'Plan version 2: +1 / -1 lines from version 1'
        )
        self.assertIn('-b\n+c', details)

    def test_an_unchanged_approval_says_so(self) -> None:
        headline, _details = notices.accepted(
            plan_version(2, 'a', 'approved'), '', new=False
        )
        self.assertEqual(headline, 'Plan version 2, unchanged')

    def test_a_first_rewrite_asks_for_approval(self) -> None:
        headline, details = notices.rewrite(1, 'plan', '', saved='v1.md')
        self.assertIn('Your move', headline)
        self.assertIn('Nothing checks it until you do', details)

    def test_a_later_rewrite_carries_every_change(self) -> None:
        headline, details = notices.rewrite(
            3, 'plan', '--- x\n+++ y\n-kept decision', saved='v3.md'
        )
        self.assertIn('+0 / -1 lines', headline)
        self.assertIn('-kept decision', details)


if __name__ == '__main__':
    unittest.main()
