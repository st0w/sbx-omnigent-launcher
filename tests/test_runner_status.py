"""A run's status record: what it says, and that it never fails a run.

Run: python -m unittest tests.test_runner_status
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import click

from sbx_omnigent.runner.errors import PipelineRunError
from sbx_omnigent.runner.plan_approval.source import RecordedApproval
from sbx_omnigent.runner.status import (
    STATUS_SUFFIX,
    RunStatus,
    plan_digest,
    status_path,
)
from sbx_omnigent.swarm_session import PlanDecision


class _StatusTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.runs = Path(tmp.name).resolve()
        self.path = status_path(str(self.runs), 'm6')
        self.ticks = iter(f't{n}' for n in range(100))
        self.status = RunStatus(
            self.path, run_id='m6', pipeline='app',
            clock=lambda: next(self.ticks),
        )

    def written(self) -> dict:
        return json.loads(Path(self.path).read_text(encoding='utf-8'))


class TestWhereItLives(unittest.TestCase):
    def test_beside_the_run_folder(self) -> None:
        self.assertEqual(
            status_path('/runs/app', 'm6'), f'/runs/app/m6{STATUS_SUFFIX}'
        )


class TestAStart(_StatusTest):
    def test_names_the_run_and_its_process(self) -> None:
        self.status.start(resumed=False)
        record = self.written()
        self.assertEqual(
            (record['pipeline'], record['run_id'], record['pid']),
            ('app', 'm6', os.getpid()),
        )

    def test_is_starting_with_no_outcome(self) -> None:
        self.status.start(resumed=False)
        record = self.written()
        self.assertEqual(
            (record['phase'], record['outcome'], record['resumed']),
            ('starting', None, False),
        )

    def test_a_resume_says_so(self) -> None:
        self.status.start(resumed=True)
        self.assertTrue(self.written()['resumed'])

    def test_every_change_is_timed(self) -> None:
        self.status.start(resumed=False)
        self.status.stage('build', module=None, planning=False)
        record = self.written()
        self.assertEqual(
            (record['started_at'], record['updated_at']), ('t0', 't2')
        )


class TestTheStage(_StatusTest):
    def test_a_planner_is_planning(self) -> None:
        self.status.stage('m1-plan', module='m1', planning=True)
        record = self.written()
        self.assertEqual(
            (record['phase'], record['stage'], record['module']),
            ('planning', 'm1-plan', 'm1'),
        )

    def test_any_other_stage_is_building(self) -> None:
        self.status.stage('build', module=None, planning=False)
        self.assertEqual(self.written()['phase'], 'building')


class TestTheApprovalWait(_StatusTest):
    def test_names_the_session_and_since_when(self) -> None:
        self.status.awaiting_approval('sess-9')
        record = self.written()
        self.assertEqual(
            (record['phase'], record['awaiting_approval'],
             record['planner_session'], record['awaiting_since']),
            ('awaiting-approval', True, 'sess-9', 't0'),
        )

    def test_its_end_keeps_the_session(self) -> None:
        self.status.awaiting_approval('sess-9')
        self.status.approval_ended()
        record = self.written()
        self.assertEqual(
            (record['phase'], record['awaiting_approval'],
             record['awaiting_since'], record['planner_session']),
            ('planning', False, None, 'sess-9'),
        )


class TestTheReviewWait(_StatusTest):
    """With --plan-approval github: the wait names the plan PR."""

    def test_names_the_pull_request_and_session(self) -> None:
        self.status.awaiting_review('sess-9', 'https://github.com/o/r/pull/7')
        record = self.written()
        self.assertEqual(
            (record['phase'], record['awaiting_approval'],
             record['planner_session'], record['plan_pull']),
            ('awaiting-approval', True, 'sess-9',
             'https://github.com/o/r/pull/7'),
        )

    def test_its_end_keeps_the_pull_request(self) -> None:
        self.status.awaiting_review('sess-9', 'https://github.com/o/r/pull/7')
        self.status.approval_ended()
        record = self.written()
        self.assertEqual(
            (record['awaiting_approval'], record['plan_pull']),
            (False, 'https://github.com/o/r/pull/7'),
        )

    def test_a_run_starts_with_none(self) -> None:
        self.status.start(resumed=False)
        self.assertIsNone(self.written()['plan_pull'])


class TestTheCandidate(_StatusTest):
    def test_its_digest_is_recorded_while_waiting(self) -> None:
        self.status.candidate('THE PLAN')
        self.assertEqual(
            self.written()['candidate_digest'], plan_digest('THE PLAN')
        )

    def test_a_refusal_says_why(self) -> None:
        self.status.refused('stale')
        self.assertEqual(self.written()['approval_refused'], 'stale')

    def test_both_end_with_the_wait(self) -> None:
        self.status.candidate('THE PLAN')
        self.status.refused('stale')
        self.status.approval_ended()
        record = self.written()
        self.assertEqual(
            (record['candidate_digest'], record['approval_refused']),
            (None, None),
        )


class TestThePlan(_StatusTest):
    def test_its_digest_is_recorded(self) -> None:
        self.status.plan('  Leap seconds roll over.\n')
        expected = hashlib.sha256(b'Leap seconds roll over.').hexdigest()
        self.assertEqual(self.written()['plan_digest'], f'sha256:{expected}')

    def test_two_plans_differ(self) -> None:
        self.assertNotEqual(plan_digest('a'), plan_digest('b'))

    def test_no_plan_has_no_digest(self) -> None:
        for plan in (None, '', '  \n'):
            with self.subTest(plan=plan):
                self.assertIsNone(plan_digest(plan))


class TestTheOutcome(_StatusTest):
    def test_a_completed_run_lists_what_it_published(self) -> None:
        self.status.awaiting_approval('sess-9')
        self.status.finish('completed', published=['https://pr/1'])
        record = self.written()
        self.assertEqual(
            (record['phase'], record['outcome'], record['published'],
             record['awaiting_approval'], record['finished_at']),
            ('finished', 'completed', ['https://pr/1'], False, 't2'),
        )

    def test_a_blocked_run_names_the_gate(self) -> None:
        self.status.finish('blocked', blocked_stage='review')
        record = self.written()
        self.assertEqual(
            (record['outcome'], record['blocked_stage']),
            ('blocked', 'review'),
        )

    def test_a_failed_run_keeps_the_error(self) -> None:
        self.status.failed(PipelineRunError('turn timed out'))
        record = self.written()
        self.assertEqual(
            (record['outcome'], record['error']),
            ('failed', 'PipelineRunError: turn timed out'),
        )

    def test_a_click_error_keeps_its_message(self) -> None:
        self.status.failed(click.ClickException('git push refused'))
        self.assertEqual(
            self.written()['error'], 'ClickException: git push refused'
        )

    def test_a_long_error_is_cut_short(self) -> None:
        self.status.failed(RuntimeError('x' * 10_000))
        self.assertEqual(len(self.written()['error']), 4000)


class TestItNeverFailsTheRun(_StatusTest):
    def test_without_a_path_nothing_is_written(self) -> None:
        status = RunStatus(None, run_id='m6', pipeline='app')
        status.start(resumed=False)
        self.assertEqual(status.record['phase'], 'starting')
        self.assertEqual(os.listdir(self.runs), [])

    def test_an_unwritable_place_is_survived(self) -> None:
        blocker = self.runs / 'file'
        blocker.write_text('')
        status = RunStatus(
            str(blocker / 'm6.status.json'), run_id='m6', pipeline='app'
        )
        status.start(resumed=False)
        self.assertEqual(status.record['phase'], 'starting')

    def test_no_temp_file_is_left(self) -> None:
        self.status.start(resumed=False)
        self.assertEqual(os.listdir(self.runs), [f'm6{STATUS_SUFFIX}'])

    def test_a_failed_write_leaves_the_last_record(self) -> None:
        self.status.start(resumed=False)
        with mock.patch('json.dump', side_effect=TypeError('no')):
            self.status.stage('build', module=None, planning=False)
        self.assertEqual(self.written()['phase'], 'starting')
        self.assertEqual(os.listdir(self.runs), [f'm6{STATUS_SUFFIX}'])


class _Source:
    def __init__(self, status: RunStatus, error: BaseException | None):
        self.status = status
        self.error = error
        self.seen: dict | None = None

    def wait(self, session: str, phrases: tuple[str, ...]) -> PlanDecision:
        self.seen = dict(self.status.record)
        if self.error is not None:
            raise self.error
        return PlanDecision(plan='THE PLAN', phrase='APPROVED')


class TestARecordedApproval(_StatusTest):
    def wait(self, error: BaseException | None = None) -> _Source:
        source = _Source(self.status, error)
        RecordedApproval(source, status=self.status).wait(
            'sess-9', ('APPROVED',)
        )
        return source

    def test_the_wait_is_recorded_while_it_lasts(self) -> None:
        source = self.wait()
        assert source.seen is not None
        self.assertEqual(
            (source.seen['awaiting_approval'], source.seen['planner_session']),
            (True, 'sess-9'),
        )

    def test_the_decision_is_passed_on(self) -> None:
        source = _Source(self.status, None)
        decision = RecordedApproval(source, status=self.status).wait(
            'sess-9', ('APPROVED',)
        )
        self.assertEqual(decision.plan, 'THE PLAN')

    def test_approval_ends_the_wait(self) -> None:
        self.wait()
        self.assertFalse(self.written()['awaiting_approval'])

    def test_ctrl_c_ends_the_wait_and_goes_on(self) -> None:
        with self.assertRaises(KeyboardInterrupt):
            self.wait(KeyboardInterrupt())
        self.assertFalse(self.written()['awaiting_approval'])


if __name__ == '__main__':
    unittest.main()
