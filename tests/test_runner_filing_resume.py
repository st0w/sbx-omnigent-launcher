"""Filing after a resume: nothing twice, and nothing left unlisted.

On 2026-11-30 a publish filed every finding and both withheld findings
summaries, then failed at the push. The resume filed both summaries a
second time, without the line linking the reviewer reports, and its
pull request listed only those two.

Run: python -m unittest tests.test_runner_filing_resume
"""

from __future__ import annotations

import unittest

from sbx_omnigent.runner.filing import FindingFiler
from sbx_omnigent.runner.parsing.dispositions import (
    DISPOSITION_ABSENT,
    DISPOSITION_FILED,
)
from sbx_omnigent.runner.records.findings import (
    _ALREADY_TRACKED,
    finding_id,
    finding_marker,
    summary_marker,
)
from sbx_omnigent.tracked_issues import TrackedIssue
from tests.support.filing import REPORT, FilingTest, vote
from tests.support.records import disposition

_REPORTS = 'docs/plans/demo-reviews.md'


class _ResumeTest(FilingTest):
    def setUp(self) -> None:
        super().setUp()
        # One finding to file, one triage withholds, one blocking report
        # nobody concluded on: one of each kind of issue.
        self.rec = self.finding('ports are unchecked', 'logs are noisy')
        self.reviews.append(
            vote(verdict='BLOCKING', blocking_report=REPORT, reviewer='bugs')
        )

    def attempt(self, run_id: str = 'r1') -> FindingFiler:
        """One publish attempt, by a new process, as a resume is."""
        filer = self.filer(run_id=run_id)
        self.triage.record_dispositions(self.triage.pending_findings(), {
            1: disposition(DISPOSITION_FILED, 'real'),
            2: disposition(DISPOSITION_ABSENT, 'gone'),
        })
        filer.publish('build', _REPORTS)
        return filer


class TestTheFirstAttempt(_ResumeTest):
    def test_it_files_one_of_each(self) -> None:
        self.attempt()
        self.assertEqual(len(self.wt.issues), 3)

    def test_each_summary_carries_its_marker(self) -> None:
        self.attempt()
        bodies = '\n'.join(body for _t, body, _l in self.wt.issues)
        for kind in ('withheld', 'unconcluded-blocking'):
            self.assertIn(summary_marker('r1', 'm0', kind), bodies)


class TestAResume(_ResumeTest):
    def test_it_files_nothing_again(self) -> None:
        self.attempt()
        self.attempt()
        self.assertEqual(len(self.wt.issues), 3)

    def test_its_pull_request_lists_every_issue_the_first_filed(
        self,
    ) -> None:
        first = self.attempt()
        again = self.attempt()
        self.assertEqual(
            sorted(url for url, _t in again.filed),
            sorted(url for url, _t in first.filed),
        )

    def test_a_finding_the_first_filed_is_recorded_as_filed(self) -> None:
        self.attempt()
        again = self.attempt()
        self.assertTrue(
            again.outcomes[finding_id(self.rec, 1)].startswith('Filed: ')
        )

    def test_the_blocking_summary_is_still_linked(self) -> None:
        first = self.attempt()
        again = self.attempt()
        self.assertIsNotNone(first.blocking_summary_url)
        self.assertEqual(
            again.blocking_summary_url, first.blocking_summary_url,
        )


class TestALaterRun(_ResumeTest):
    def test_files_its_own_summaries(self) -> None:
        self.attempt()
        self.attempt(run_id='r2')
        self.assertEqual(len(self.wt.issues), 5)

    def test_does_not_list_an_earlier_runs_finding(self) -> None:
        # The finding id is the same, so it is not filed again; but this
        # run did not file it, so its pull request does not claim it.
        first = self.attempt()
        later = self.attempt(run_id='r2')
        (url, _title), = [
            entry for entry in first.filed
            if 'summary' not in entry[1]
        ]
        self.assertNotIn(url, [u for u, _t in later.filed])
        self.assertEqual(
            later.outcomes[finding_id(self.rec, 1)], _ALREADY_TRACKED,
        )


class TestAnIssueWithoutACampaignLine(FilingTest):
    def test_is_not_listed(self) -> None:
        rec = self.finding('ports are unchecked')
        self.wt.tracked = [TrackedIssue(
            url='https://github.com/org/proj/issues/9', title='by hand',
            body=finding_marker(finding_id(rec, 1)),
        )]
        filer = self.filer()
        filer.publish('build', _REPORTS)
        self.assertEqual(filer.filed, [])


if __name__ == '__main__':
    unittest.main()
