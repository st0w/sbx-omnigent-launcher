"""Filing: putting triaged findings where a human looks.

Run: python -m unittest tests.test_runner_filing
"""

from __future__ import annotations

import unittest

from sbx_omnigent.runner.parsing.dispositions import (
    DISPOSITION_ABSENT,
    DISPOSITION_DUPLICATE,
    DISPOSITION_FILED,
)
from sbx_omnigent.runner.records.findings import (
    blocking_finding_id,
    finding_id,
    finding_marker,
)
from sbx_omnigent.runner.records.reviews import ReviewRecord
from sbx_omnigent.tracked_issues import TrackedIssue
from tests.support.filing import REPORT, FilingTest, vote
from tests.support.records import disposition


class TestFilingFindings(FilingTest):
    def test_a_new_finding_is_filed_as_an_issue(self) -> None:
        filer = self.filer()
        rec = self.finding('ports are unchecked')
        filer.publish('build', 'docs/plans/demo-reviews.md')
        (title, body, labels), = self.wt.issues
        self.assertIn(finding_marker(finding_id(rec, 1)), body)
        self.assertEqual(labels, ('finding',))
        url = 'https://github.com/org/proj/issues/1'
        self.assertEqual(filer.filed, [(url, title)])
        self.assertEqual(filer.outcomes[finding_id(rec, 1)], f'Filed: {url}')

    def test_a_finding_already_in_the_tracker_is_not_filed_again(self) -> None:
        filer = self.filer()
        rec = self.finding('ports are unchecked')
        self.wt.tracked = [TrackedIssue(
            url='https://github.com/org/proj/issues/9', title='old',
            body=finding_marker(finding_id(rec, 1)),
        )]
        filer.publish('build', None)
        self.assertEqual(self.wt.issues, [])
        self.assertIn('Already tracked', filer.outcomes[finding_id(rec, 1)])

    def test_an_unreadable_tracker_files_nothing(self) -> None:
        # Every id would look absent: filing then fills the tracker
        # with duplicates.
        filer = self.filer()
        self.finding('ports are unchecked')
        self.wt.readable = False
        filer.publish('build', None)
        self.assertEqual(self.wt.issues, [])

    def test_a_withheld_finding_is_summarised_with_its_reason(self) -> None:
        filer = self.filer()
        rec = self.finding('ports are unchecked')
        self.triage.dispositions[finding_id(rec, 1)] = disposition(
            DISPOSITION_ABSENT, 'checked ports.rs:40',
        )
        filer.publish('build', None)
        (title, body, _labels), = self.wt.issues
        self.assertIn('verified against the code and withheld', title)
        self.assertIn('checked ports.rs:40', body)
        self.assertIn('Withheld by triage', filer.outcomes[finding_id(rec, 1)])

    def test_a_failed_create_is_recorded_and_not_listed(self) -> None:
        filer = self.filer()
        rec = self.finding('ports are unchecked')
        self.wt.create_ok = False
        filer.publish('build', None)
        self.assertEqual(filer.filed, [])
        self.assertIn('Could not be filed', filer.outcomes[finding_id(rec, 1)])


class TestScanFindings(FilingTest):
    def test_a_scan_finding_carries_its_severity_label(self) -> None:
        filer = self.filer()
        self.finding('[security-high] SQL built from input', stage='scan')
        filer.publish('build', None)
        (_title, _body, labels), = self.wt.issues
        self.assertEqual(labels, ('finding', 'security-high'))

    def test_the_labels_are_created_once_per_run(self) -> None:
        filer = self.filer()
        self.finding('[security-high] a', '[security-low] b', stage='scan')
        filer.publish('build', None)
        self.assertEqual(self.wt.label_calls, 1)

    def test_only_a_scans_latest_round_is_published(self) -> None:
        # Earlier rounds describe code the writer has since changed.
        filer = self.filer()
        self.finding('[security-low] old', stage='scan', round_no=1)
        self.finding('[security-low] new', stage='scan', round_no=2)
        filer.publish('build', None)
        titles = [title for title, _b, _l in self.wt.issues]
        self.assertEqual(len(titles), 1)
        self.assertIn('new', titles[0])


class TestFilingBlockingClaims(FilingTest):
    def blocked(self, verdicts: dict) -> ReviewRecord:
        rec = vote(verdict='BLOCKING', blocking_report=REPORT)
        self.reviews.append(rec)
        self.triage.record_blocking_dispositions(
            self.triage.pending_blocking_reports(), verdicts,
        )
        return rec

    def test_a_claim_that_reproduces_is_filed(self) -> None:
        filer = self.filer()
        rec = self.blocked({(1, 1): disposition(DISPOSITION_FILED, 'real')})
        filer.publish('build', None)
        (_title, body, _labels), = self.wt.issues
        ident = blocking_finding_id(rec, 1)
        self.assertIn(finding_marker(ident), body)
        self.assertTrue(filer.outcomes[ident].startswith('Filed: '))

    def test_a_report_nobody_concluded_on_is_named_in_one_issue(self) -> None:
        filer = self.filer()
        self.blocked({})
        filer.publish('build', None)
        (title, _body, _labels), = self.wt.issues
        self.assertIn('reached no conclusion', title)
        self.assertEqual(
            filer.blocking_summary_url, 'https://github.com/org/proj/issues/1',
        )

    def test_a_claim_triage_kept_out_is_summarised(self) -> None:
        filer = self.filer()
        rec = self.blocked({(1, 1): disposition(DISPOSITION_ABSENT, 'fixed')})
        filer.publish('build', None)
        (title, _body, _labels), = self.wt.issues
        self.assertIn('withheld', title)
        self.assertIn('Withheld', filer.outcomes[blocking_finding_id(rec, 1)])

    def test_a_blocking_duplicate_of_a_finding_is_filed_as_blocking(
        self,
    ) -> None:
        # 2026-11-30: the blocking claim was withheld as a duplicate of
        # a non-blocking finding, and shipped tracked as non-blocking.
        filer = self.filer()
        note = self.finding('the client follows redirects')
        self.triage.record_dispositions(
            self.triage.pending_findings(),
            {1: disposition(DISPOSITION_FILED, 'real')},
        )
        rec = self.blocked({(1, 1): disposition(
            DISPOSITION_DUPLICATE, 'of 1 — google.py:88 follows redirects',
        )})
        filer.publish('build', None)
        bodies = '\n'.join(body for _t, body, _l in self.wt.issues)
        self.assertIn(finding_marker(blocking_finding_id(rec, 1)), bodies)
        self.assertIn('**Raised as BLOCKING**', bodies)
        self.assertNotIn(finding_marker(finding_id(note, 1)), bodies)


class TestEachModuleStartsClean(FilingTest):
    def test_a_new_module_forgets_the_last_ones_records(self) -> None:
        # Each module's PR lists only its own issues.
        filer = self.filer()
        self.finding('ports are unchecked')
        filer.publish('build', None)
        filer.blocking_summary_url = 'https://github.com/org/proj/issues/9'
        filer.start_module()
        self.assertEqual(
            (filer.filed, filer.outcomes, filer.blocking_summary_url),
            ([], {}, None),
        )


class TestTheLedgerWithoutATracker(FilingTest):
    def test_findings_are_appended_to_the_ledger(self) -> None:
        filer = self.filer(mode='local')
        self.finding('ports are unchecked')
        filer.publish('build', 'docs/plans/demo-reviews.md')
        (_tree, path, text), = self.wt.written
        self.assertEqual(path, 'docs/plans/demo-findings.md')
        self.assertIn('ports are unchecked', text)
        self.assertEqual(self.wt.issues, [])

    def test_a_ledger_that_already_holds_them_is_left_alone(self) -> None:
        filer = self.filer(mode='local')
        self.finding('ports are unchecked')
        filer.publish('build', None)
        self.wt.files['docs/plans/demo-findings.md'] = self.wt.written[0][2]
        filer.publish('build', None)
        self.assertEqual(len(self.wt.commits), 1)

    def test_no_findings_commits_nothing(self) -> None:
        self.filer(mode='local').publish('build', None)
        self.assertEqual(self.wt.written, [])


if __name__ == '__main__':
    unittest.main()
