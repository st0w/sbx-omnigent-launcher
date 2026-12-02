"""A plan is approved only by a record naming its exact digest.

Run: python -m unittest tests.test_runner_digest_approval
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path

from sbx_omnigent.runner.plan_approval.approval_record import approval_path
from sbx_omnigent.runner.plan_approval.digest import (
    DigestApproval,
    candidate_path,
)
from sbx_omnigent.runner.status import RunStatus, plan_digest, status_path
from sbx_omnigent.swarm_session import SwarmSessionError, SwarmSessionGone

PHRASES = ('APPROVED', 'APPROVED AS IS')
PLAN = '# Plan\n\n## Steps\n1. build it\n'
LATER = '# Plan\n\n## Steps\n1. build it\n2. test it\n'


def _message(item_id: str, role: str, text: str) -> dict[str, object]:
    return {
        'id': item_id,
        'type': 'message',
        'role': role,
        'content': [{'type': 'output_text', 'text': text}],
    }


class _Planner:
    """The planner session: its items and whether it is busy."""

    def __init__(self) -> None:
        self.items: list[dict[str, object]] = [
            _message('u1', 'user', 'the brief'),
            _message('a1', 'assistant', PLAN),
        ]
        self.status = 'idle'
        self.notices: list[str] = []
        self.gone = False
        self.flaky = 0

    def get_status(self, session: str) -> dict[str, object]:
        if self.gone:
            raise SwarmSessionGone('404')
        return {'status': self.status}

    def read_items(
        self, session: str, *, tail: int | None = None
    ) -> list[dict[str, object]]:
        if self.gone:
            raise SwarmSessionGone('404')
        if self.flaky:
            self.flaky -= 1
            raise SwarmSessionError('502')
        return list(self.items[-tail:] if tail else self.items)

    def post_notice(
        self, session: str, headline: str, details: str = ''
    ) -> bool:
        self.notices.append(headline)
        return True


class _Case(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.runs = str(Path(tmp.name).resolve())
        self.status = RunStatus(
            status_path(self.runs, 'm6'), run_id='m6', pipeline='app'
        )
        self.planner = _Planner()
        self.polls = 0
        self.on_poll: Callable[[int], None] = lambda _n: None
        self.said: list[str] = []
        self.source = DigestApproval(
            self.planner,
            status=self.status,
            runs=self.runs,
            run_id='m6',
            sleep=self.sleep,
            echo=self.said.append,
        )

    def sleep(self, _seconds: float) -> None:
        self.polls += 1
        if self.polls > 50:
            raise AssertionError('the wait never ended')
        self.on_poll(self.polls)

    def approve(
        self, digest: str | None, *, phrase: str = 'APPROVED', **extra: object
    ) -> None:
        record = {'version': 1, 'digest': digest, 'phrase': phrase, **extra}
        path = approval_path(self.runs, 'm6')
        with open(path, 'w', encoding='utf-8') as fh:
            json.dump(record, fh)
        os.chmod(path, 0o600)

    def approve_on(self, poll: int, digest: str | None, **kw: object) -> None:
        def act(n: int) -> None:
            if n == poll:
                self.approve(digest, **kw)
        self.on_poll = act

    def recorded(self) -> dict:
        return json.loads(
            Path(status_path(self.runs, 'm6')).read_text(encoding='utf-8')
        )

    def candidate(self) -> str:
        return Path(candidate_path(self.runs, 'm6')).read_text(
            encoding='utf-8'
        )


class TestPaths(unittest.TestCase):
    def test_both_records_sit_beside_the_status_record(self) -> None:
        runs = '/runs/app'
        self.assertEqual(
            (approval_path(runs, 'm6'), candidate_path(runs, 'm6')),
            (f'{runs}/m6.approval.json', f'{runs}/m6.plan.md'),
        )


class TestApproved(_Case):
    def test_the_digest_of_the_plan_shown_approves_it(self) -> None:
        self.approve_on(1, plan_digest(PLAN))
        decision = self.source.wait('sess', PHRASES)
        self.assertEqual((decision.plan, decision.phrase), (PLAN, 'APPROVED'))

    def test_the_record_is_used_up(self) -> None:
        self.approve_on(1, plan_digest(PLAN))
        self.source.wait('sess', PHRASES)
        self.assertFalse(os.path.exists(approval_path(self.runs, 'm6')))

    def test_approved_as_is_is_passed_on(self) -> None:
        self.approve_on(1, plan_digest(PLAN), phrase='APPROVED AS IS')
        decision = self.source.wait('sess', PHRASES)
        self.assertEqual(decision.phrase, 'APPROVED AS IS')

    def test_a_record_written_before_the_wait_still_counts(self) -> None:
        # It names the exact plan, so when it arrived does not matter.
        self.approve(plan_digest(PLAN))
        self.assertEqual(self.source.wait('sess', PHRASES).plan, PLAN)


class TestTheCandidate(_Case):
    def test_the_plan_and_its_digest_are_published(self) -> None:
        self.approve_on(2, plan_digest(PLAN))
        self.source.wait('sess', PHRASES)
        self.assertEqual(self.candidate(), PLAN)

    def test_the_status_names_the_digest_while_it_waits(self) -> None:
        seen: list[object] = []

        def act(n: int) -> None:
            seen.append(self.recorded()['candidate_digest'])
            if n == 1:
                self.approve(plan_digest(PLAN))
        self.on_poll = act
        self.source.wait('sess', PHRASES)
        self.assertEqual(seen, [plan_digest(PLAN)])

    def test_a_new_message_replaces_the_candidate(self) -> None:
        def act(n: int) -> None:
            if n == 1:
                self.planner.items.append(_message('a2', 'assistant', LATER))
            if n == 2:
                self.approve(plan_digest(LATER))
        self.on_poll = act
        self.assertEqual(self.source.wait('sess', PHRASES).plan, LATER)
        self.assertEqual(self.candidate(), LATER)

    def test_nothing_is_published_while_the_planner_writes(self) -> None:
        self.planner.status = 'running'
        published: list[bool] = []

        def act(n: int) -> None:
            published.append(
                os.path.exists(candidate_path(self.runs, 'm6'))
            )
            if n == 2:
                self.planner.status = 'idle'
            if n == 3:
                self.approve(plan_digest(PLAN))
        self.on_poll = act
        self.source.wait('sess', PHRASES)
        self.assertEqual(published, [False, False, True])

    def test_runner_notices_are_never_the_plan(self) -> None:
        self.planner.items.append({
            'id': 'n1', 'type': 'error',
            'message': 'Your move', 'level': 'info',
        })
        self.approve_on(1, plan_digest(PLAN))
        self.assertEqual(self.source.wait('sess', PHRASES).plan, PLAN)


class TestRefused(_Case):
    def refused_then_approved(
        self, digest: str | None, **extra: object
    ) -> list[str]:
        def act(n: int) -> None:
            if n == 1:
                self.approve(digest, **extra)
            if n == 2:
                refusal.append(self.recorded()['approval_refused'])
                self.approve(plan_digest(PLAN))
        refusal: list[str] = []
        self.on_poll = act
        self.assertEqual(self.source.wait('sess', PHRASES).plan, PLAN)
        return refusal

    def test_another_plans_digest_is_refused(self) -> None:
        (why,) = self.refused_then_approved(digest=plan_digest(LATER))
        self.assertIn('does not match', why)
        self.assertTrue(any('refused' in n for n in self.planner.notices))

    def test_an_approval_of_an_earlier_message_is_refused(self) -> None:
        # The planner wrote again after the human read the plan.
        def act(n: int) -> None:
            if n == 1:
                self.planner.items.append(_message('a2', 'assistant', LATER))
                self.approve(plan_digest(PLAN))
            if n == 2:
                self.approve(plan_digest(LATER))
        self.on_poll = act
        self.assertEqual(self.source.wait('sess', PHRASES).plan, LATER)
        self.assertEqual(self.polls, 2)

    def test_a_phrase_not_offered_is_refused(self) -> None:
        def act(n: int) -> None:
            if n == 1:
                self.approve(plan_digest(PLAN), phrase='APPROVED AS IS')
            if n == 2:
                self.approve(plan_digest(PLAN))
        self.on_poll = act
        decision = self.source.wait('sess', ('APPROVED',))
        self.assertEqual(decision.phrase, 'APPROVED')

    def test_a_record_it_cannot_read_is_refused(self) -> None:
        def act(n: int) -> None:
            if n == 1:
                Path(approval_path(self.runs, 'm6')).write_text('not json')
            if n == 2:
                self.approve(plan_digest(PLAN))
        self.on_poll = act
        self.source.wait('sess', PHRASES)
        self.assertEqual(self.polls, 2)

    def test_a_refusal_that_repeats_is_shown_once(self) -> None:
        os.mkdir(approval_path(self.runs, 'm6'))

        def act(n: int) -> None:
            if n == 3:
                os.rmdir(approval_path(self.runs, 'm6'))
                self.approve(plan_digest(PLAN))
        self.on_poll = act
        self.source.wait('sess', PHRASES)
        refused = [n for n in self.planner.notices if 'refused' in n]
        self.assertEqual(len(refused), 1)

    def test_the_same_refusal_of_a_new_record_is_shown_again(self) -> None:
        def act(n: int) -> None:
            if n in (1, 3):
                self.approve(plan_digest(LATER))
            if n == 5:
                self.approve(plan_digest(PLAN))
        self.on_poll = act
        self.source.wait('sess', PHRASES)
        refused = [n for n in self.planner.notices if 'refused' in n]
        self.assertEqual(len(refused), 2)

    def test_a_refusal_is_cleared_once_the_wait_ends(self) -> None:
        self.refused_then_approved(digest=plan_digest(LATER))
        self.status.approval_ended()
        self.assertIsNone(self.recorded()['approval_refused'])

    def test_a_record_waits_while_the_planner_writes(self) -> None:
        # Not decided against a plan still being written.
        self.planner.status = 'running'
        self.approve(plan_digest(PLAN))

        def act(n: int) -> None:
            if n == 2:
                self.planner.status = 'idle'
        self.on_poll = act
        self.assertEqual(self.source.wait('sess', PHRASES).plan, PLAN)


class TestTypedApprovals(_Case):
    def redirects(self) -> list[str]:
        return [
            n for n in self.planner.notices
            if n.startswith('A typed approval')
        ]

    def test_a_typed_approval_does_not_count_and_is_answered(self) -> None:
        def act(n: int) -> None:
            if n == 1:
                self.planner.items.append(_message('u2', 'user', 'APPROVED'))
            if n == 3:
                self.approve(plan_digest(PLAN))
        self.on_poll = act
        self.source.wait('sess', PHRASES)
        self.assertEqual(self.polls, 3)
        self.assertEqual(len(self.redirects()), 1)  # once, not on every poll

    def test_a_typed_approval_from_before_the_wait_is_ignored(self) -> None:
        self.planner.items.append(_message('u0', 'user', 'APPROVED'))
        self.approve_on(1, plan_digest(PLAN))
        self.source.wait('sess', PHRASES)
        self.assertEqual(self.redirects(), [])

    def test_the_wait_opens_with_how_to_approve(self) -> None:
        self.approve_on(1, plan_digest(PLAN))
        self.source.wait('sess', PHRASES)
        self.assertIn('approve', self.planner.notices[0].lower())


class TestTheSession(_Case):
    def test_a_gone_session_ends_the_wait(self) -> None:
        self.planner.gone = True
        with self.assertRaises(SwarmSessionGone):
            self.source.wait('sess', PHRASES)

    def test_a_failed_read_is_retried(self) -> None:
        self.planner.flaky = 2
        self.approve_on(3, plan_digest(PLAN))
        self.assertEqual(self.source.wait('sess', PHRASES).plan, PLAN)


if __name__ == '__main__':
    unittest.main()
