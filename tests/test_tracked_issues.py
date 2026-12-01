"""The publish repository's issues, as the runner reads them.

Run: python -m unittest tests.test_tracked_issues
"""

from __future__ import annotations

import unittest

from sbx_omnigent.tracked_issues import (
    TrackedIssue,
    find_issue,
    parse_issue_list,
)

_ONE = TrackedIssue(
    url='https://x/1', title='first', body='a\n<!-- m1 -->'
)
_TWO = TrackedIssue(
    url='https://x/2', title='second', body='b\n<!-- m2 -->'
)


class TestReadingTheListing(unittest.TestCase):
    def test_each_issue_is_read(self) -> None:
        self.assertEqual(parse_issue_list(
            '[{"url": "https://x/1", "title": "first",'
            ' "body": "a\\n<!-- m1 -->"}]'
        ), [_ONE])

    def test_no_issues_is_an_empty_list(self) -> None:
        self.assertEqual(parse_issue_list('[]'), [])

    def test_a_field_gh_adds_is_ignored(self) -> None:
        self.assertEqual(parse_issue_list(
            '[{"url": "https://x/1", "title": "first",'
            ' "body": "a\\n<!-- m1 -->", "number": 1}]'
        ), [_ONE])


class TestAnUnreadableListing(unittest.TestCase):
    """None, never empty: empty would file everything again."""

    def test_not_json(self) -> None:
        self.assertIsNone(parse_issue_list('gh: rate limited'))

    def test_not_a_list(self) -> None:
        self.assertIsNone(parse_issue_list('{"url": "https://x/1"}'))

    def test_an_item_that_is_not_an_object(self) -> None:
        self.assertIsNone(parse_issue_list('["https://x/1"]'))

    def test_a_missing_field(self) -> None:
        self.assertIsNone(
            parse_issue_list('[{"url": "https://x/1", "title": "t"}]')
        )

    def test_a_field_of_the_wrong_type(self) -> None:
        self.assertIsNone(parse_issue_list(
            '[{"url": "https://x/1", "title": "t", "body": null}]'
        ))


class TestFindingAnIssue(unittest.TestCase):
    def test_by_its_marker(self) -> None:
        self.assertEqual(find_issue([_ONE, _TWO], '<!-- m2 -->'), _TWO)

    def test_none_carries_it(self) -> None:
        self.assertIsNone(find_issue([_ONE, _TWO], '<!-- m3 -->'))


if __name__ == '__main__':
    unittest.main()
