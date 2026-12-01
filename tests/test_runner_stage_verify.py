"""The verify stage: findings checked against the code before filing.

Run: python -m unittest tests.test_runner_stage_verify
"""

from __future__ import annotations

import threading
import unittest
from unittest import mock

import click

from sbx_omnigent.pipeline.model import PipelineStage
from sbx_omnigent.runner.context import RunContext
from sbx_omnigent.runner.parsing.dispositions import (
    DISPOSITION_ABSENT,
    DISPOSITION_FILED,
)
from sbx_omnigent.runner.prompts.plan_of_record import (
    FOR_TRIAGE,
    plan_block,
)
from sbx_omnigent.runner.prompts.triage import verify_instruction
from sbx_omnigent.runner.records.findings import (
    blocking_finding_id,
    finding_id,
)
from sbx_omnigent.runner.records.reviews import ReviewRecord
from sbx_omnigent.runner.stages.verify import VerifyStage
from sbx_omnigent.runner.triage import FindingTriage

_STAGE = PipelineStage(
    id='triage', run=('sec',), needs=('build',), verifies='findings',
)

_BLOCKING_REPORT = (
    '### Blocking findings\n\n'
    '1. `SessionCredentials` is a plain dataclass, so `repr()` prints '
    'the access key verbatim.\n\n'
    'VERDICT: BLOCKING'
)


def _approval(*findings: str) -> ReviewRecord:
    return ReviewRecord(
        chunk='m0', stage='review', reviewer='sec', round_no=1,
        verdict='APPROVED', findings=findings, defects=findings,
    )


def _block() -> ReviewRecord:
    return ReviewRecord(
        chunk='m0', stage='review-a', reviewer='bugs', round_no=1,
        verdict='BLOCKING', target='impl-a', blocking_report=_BLOCKING_REPORT,
    )


class TestTheInstruction(unittest.TestCase):
    def setUp(self) -> None:
        self.reviews = [
            _approval('ports are unchecked', 'impl-b skips pagination'),
            _block(),
        ]
        self.triage = FindingTriage(chunk_reviews=lambda: self.reviews)

    def test_findings_are_asked_by_number_not_by_id(self) -> None:
        # A verifier echoing 'm0/-/sec/r1#1' back correctly is a
        # transcription task with a silent failure mode: a mistyped id
        # re-files the finding it was meant to close.
        instruction = verify_instruction(self.triage.pending_findings())
        self.assertIn('1. [raised by sec', instruction)
        self.assertIn('2. [raised by sec', instruction)
        self.assertNotIn('m0/-/sec/r1#1', instruction)

    def test_unsure_means_file_it(self) -> None:
        instruction = verify_instruction(self.triage.pending_findings())
        self.assertIn('a wasted triage is cheap', instruction.lower())

    def test_the_blocking_reports_are_asked_about(self) -> None:
        instruction = verify_instruction(
            self.triage.pending_findings(),
            self.triage.pending_blocking_reports(),
        )
        self.assertIn('BLOCKING-DISPOSITIONS:', instruction)
        self.assertIn('Report 1', instruction)
        self.assertIn('prints the access key', instruction)

    def test_the_findings_are_still_asked_about_beside_them(self) -> None:
        instruction = verify_instruction(
            self.triage.pending_findings(),
            self.triage.pending_blocking_reports(),
        )
        self.assertIn('`DISPOSITIONS:`', instruction)
        self.assertIn('skips pagination', instruction)

    def test_the_plan_comes_first_and_settles_a_finding(self) -> None:
        # A finding against what the plan settled is `decided`, and the
        # plan is not committed in the verifier's mount yet.
        instruction = verify_instruction(
            self.triage.pending_findings(), plan='Ports are u16.',
        )
        self.assertTrue(instruction.startswith('--- The approved plan'))
        self.assertIn('Ports are u16.', instruction)
        self.assertIn(FOR_TRIAGE, instruction)

    def test_without_a_plan_nothing_is_said_of_one(self) -> None:
        instruction = verify_instruction(self.triage.pending_findings())
        self.assertNotIn(FOR_TRIAGE, instruction)

    def test_a_blank_plan_is_no_plan(self) -> None:
        self.assertEqual(plan_block('  \n', FOR_TRIAGE), '')

    def test_reports_alone_ask_only_about_the_reports(self) -> None:
        instruction = verify_instruction(
            [], self.triage.pending_blocking_reports(),
        )
        self.assertNotIn('`DISPOSITIONS:`', instruction)
        self.assertIn('BLOCKING-DISPOSITIONS:', instruction)


class _StageTest(unittest.TestCase):
    def setUp(self) -> None:
        echo = mock.patch.object(click, 'echo')
        self.echo = echo.start()
        self.addCleanup(echo.stop)
        self.reviews: list[ReviewRecord] = []
        self.triage = FindingTriage(chunk_reviews=lambda: self.reviews)
        self.wt = mock.Mock()
        self.wt.create_node_worktree.return_value = '/w/triage'
        self.ctx = RunContext(
            config=mock.Mock(), worktrees=self.wt, sessions=mock.Mock(),
            run_id='r1', nodes={}, stage_by_id={'triage': _STAGE},
            lock=threading.RLock(), max_rounds=2,
        )
        self.driver = mock.Mock()
        self.driver.create.return_value = 's-triage'
        self.driver.drive.return_value = ''
        self.briefing = mock.Mock()
        self.briefing.approved_plan.return_value = None

    def run_stage(self) -> None:
        VerifyStage(
            self.ctx, triage=self.triage, driver=self.driver,
            briefing=self.briefing,
        ).run(_STAGE)


class TestNothingToCheck(_StageTest):
    def test_no_verifier_is_started(self) -> None:
        self.run_stage()
        self.driver.create.assert_not_called()
        self.wt.create_node_worktree.assert_not_called()


class TestTheVerifiersTurn(_StageTest):
    def setUp(self) -> None:
        super().setUp()
        self.reviews.append(_approval('ports are unchecked'))

    def test_it_reads_a_fresh_clone(self) -> None:
        # After a gate fix the stage runs again, and must read the
        # branch as it now is.
        self.run_stage()
        self.wt.create_node_worktree.assert_called_once_with(
            'r1', 'triage', from_node=None, replace=True,
        )

    def test_its_session_is_read_only(self) -> None:
        self.run_stage()
        self.driver.create.assert_called_once_with(
            'sec', '/w/triage', 'ro', 'triage',
        )

    def test_it_is_given_the_approved_plan(self) -> None:
        self.briefing.approved_plan.return_value = 'Ports are u16.'
        self.run_stage()
        self.assertIn('Ports are u16.', self.driver.drive.call_args.args[1])

    def test_it_is_recorded_as_a_verify_node(self) -> None:
        self.driver.drive.return_value = 'reply'
        self.run_stage()
        node = self.ctx.nodes['triage']
        self.assertEqual(
            (node.kind, node.session, node.output),
            ('verify', 's-triage', 'reply'),
        )


class TestWhatItConcluded(_StageTest):
    def test_each_finding_s_conclusion_is_kept(self) -> None:
        rec = _approval('ports are unchecked', 'logs are noisy')
        self.reviews.append(rec)
        self.driver.drive.return_value = (
            'DISPOSITIONS:\n- 1: reproduces — real\n- 2: absent — gone\n'
        )
        self.run_stage()
        self.assertEqual(
            [self.triage.dispositions[finding_id(rec, i)].verdict
             for i in (1, 2)],
            [DISPOSITION_FILED, DISPOSITION_ABSENT],
        )

    def test_an_unreadable_reply_withholds_nothing(self) -> None:
        # Fails open: with no conclusion, every finding files.
        self.reviews.append(_approval('ports are unchecked'))
        self.driver.drive.return_value = 'I looked around.'
        self.run_stage()
        self.assertEqual(self.triage.dispositions, {})

    def test_each_blocking_claim_s_conclusion_is_kept(self) -> None:
        rec = _block()
        self.reviews.append(rec)
        self.driver.drive.return_value = (
            'BLOCKING-DISPOSITIONS:\n'
            '- B1.1: reproduces — repr() prints the key\n'
        )
        self.run_stage()
        ident = blocking_finding_id(rec, 1)
        self.assertEqual(
            self.triage.blocking_claims, {ident: 'repr() prints the key'},
        )

    def test_the_run_says_what_it_concluded(self) -> None:
        self.reviews.append(_approval('ports are unchecked'))
        self.driver.drive.return_value = (
            'DISPOSITIONS:\n- 1: absent — gone\n'
        )
        self.run_stage()
        said = ' '.join(str(c.args[0]) for c in self.echo.call_args_list)
        self.assertIn('1 finding(s) checked, 0 to file, 1 withheld', said)


if __name__ == '__main__':
    unittest.main()
