"""Issues and labels on the publish repository, through ``gh``.

Every call goes through the publish identity's runner; these tests
hand :class:`GitHubCalls` a fake one and check the argv it is given.

Run: .venv/bin/python -m unittest tests.test_github_calls
"""

from __future__ import annotations

import unittest

import click

from sbx_omnigent.github_calls import GitHubCalls
from sbx_omnigent.tracked_issues import TrackedIssue

_REPO = 'https://github.com/org/proj'


class TestCreateIssue(unittest.TestCase):
    def test_create_issue_argv_and_label_fallback(self) -> None:
        # A label the repo does not have makes `gh` refuse the WHOLE
        # call, which would lose the finding. Retry once without it.
        calls: list[list[str]] = []

        def run_publish(cmd: list[str]) -> str:
            calls.append(cmd)
            if '--label' in cmd:
                raise click.ClickException('could not add label: finding')
            return 'https://github.com/org/proj/issues/7\n'

        url = GitHubCalls(run_publish=run_publish).create_issue(
            _REPO, title='t', body='b', labels=('finding',),
        )
        self.assertEqual(url, 'https://github.com/org/proj/issues/7')
        self.assertEqual(len(calls), 2, 'it did not retry without label')
        self.assertIn('--label', calls[0])
        self.assertNotIn('--label', calls[1])
        self.assertEqual(calls[1][:5],
                         ['gh', 'issue', 'create', '-R', 'org/proj'])

    def test_create_issue_applies_every_label(self) -> None:
        calls: list[list[str]] = []

        def run_publish(cmd: list[str]) -> str:
            calls.append(cmd)
            return 'u'

        GitHubCalls(run_publish=run_publish).create_issue(
            _REPO, title='t', body='b',
            labels=('finding', 'security-high'),
        )
        argv = calls[0]
        given = [argv[i + 1] for i, a in enumerate(argv) if a == '--label']
        self.assertEqual(given, ['finding', 'security-high'])

    def test_create_issue_without_labels_does_not_retry(self) -> None:
        calls: list[list[str]] = []

        def boom(cmd: list[str]) -> str:
            calls.append(cmd)
            raise click.ClickException('offline')

        self.assertIsNone(GitHubCalls(run_publish=boom).create_issue(
            _REPO, title='t', body='b'
        ))
        self.assertEqual(len(calls), 1)


class TestEnsureLabels(unittest.TestCase):
    def _labels(
        self, existing: str, fail_create: bool = False
    ) -> tuple[bool, list[list[str]]]:
        calls: list[list[str]] = []

        def run_publish(cmd: list[str]) -> str:
            calls.append(cmd)
            if cmd[:3] == ['gh', 'label', 'list']:
                return existing
            if fail_create:
                raise click.ClickException('HTTP 403')
            return ''

        ok = GitHubCalls(run_publish=run_publish).ensure_labels(_REPO, (
            ('security-high', 'd93f0b', 'High severity'),
            ('security-low', 'c5def5', 'Low severity'),
        ))
        return ok, calls

    def test_ensure_labels_creates_only_the_missing_ones(self) -> None:
        ok, calls = self._labels(
            '[{"name": "finding"}, {"name": "Security-High"}]'
        )
        self.assertTrue(ok)
        listing, *creates = calls
        self.assertEqual(
            listing[:5], ['gh', 'label', 'list', '-R', 'org/proj']
        )
        self.assertIn('--json', listing)
        self.assertEqual(len(creates), 1)
        self.assertEqual(
            creates[0][:6],
            ['gh', 'label', 'create', 'security-low', '-R', 'org/proj'],
        )
        self.assertIn('c5def5', creates[0])
        self.assertNotIn('--force', creates[0])

    def test_ensure_labels_reports_a_failed_create(self) -> None:
        ok, _calls = self._labels('[]', fail_create=True)
        self.assertFalse(ok)

    def test_ensure_labels_creates_nothing_when_it_cannot_list(self) -> None:
        for listing in ('not json', '{"name": "x"}', '[{"nom": "x"}]'):
            with self.subTest(listing=listing):
                ok, calls = self._labels(listing)
                self.assertFalse(ok)
                self.assertEqual(len(calls), 1)


class TestListIssues(unittest.TestCase):
    def test_issue_listing_includes_closed(self) -> None:
        # state=all matters: re-filing something a human already closed
        # is the one behaviour that would make the tracker worthless.
        seen: list[list[str]] = []
        listing = '[{"url": "u", "title": "t", "body": "b"}]'

        def run_publish(cmd: list[str]) -> str:
            seen.append(cmd)
            return listing

        self.assertEqual(
            GitHubCalls(run_publish=run_publish).list_issues(_REPO),
            [TrackedIssue(url='u', title='t', body='b')],
        )
        self.assertIn('--state', seen[0])
        self.assertIn('all', seen[0])

    def test_an_unreadable_listing_is_none(self) -> None:
        def boom(cmd: list[str]) -> str:
            raise click.ClickException('offline')

        # None, not '' — unreadable must not read as "no issues".
        self.assertIsNone(GitHubCalls(run_publish=boom).list_issues(_REPO))


if __name__ == '__main__':
    unittest.main()
