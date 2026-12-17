"""The final gate on GitHub, and the publish token it refuses.

Run: python -m unittest tests.test_plan_github_gate
"""

from __future__ import annotations

import unittest
from collections.abc import Sequence

import click

from sbx_omnigent.runner.errors import PipelineRunError
from sbx_omnigent.runner.plan_approval.approved import (
    ApprovedPlan,
    ChangesAsked,
)
from sbx_omnigent.runner.plan_approval.github_gate import (
    GitHubGate,
    refuse_approver_token,
)
from sbx_omnigent.runner.plan_approval.github_review import Review
from sbx_omnigent.runner.plan_approval.plan_pull import Proposal
from sbx_omnigent.runner.status import RunStatus

_PR = 'https://github.com/o/r/pull/7'
_REVIEW = Review.model_validate({
    'id': 9,
    'user': {'id': 1001, 'login': 'someone'},
    'state': 'APPROVED',
    'commit_id': 'a' * 40,
    'html_url': f'{_PR}#pullrequestreview-9',
})
_PROPOSAL = Proposal(
    url=_PR, number=7, commit='a' * 40, path='docs/plans/p.md'
)
_APPROVED = ApprovedPlan(
    review=9, url=f'{_PR}#pullrequestreview-9', pull=7, commit='a' * 40,
    approver=1001,
)


class _Pull:
    """The plan pull request, recording what the gate asks of it."""

    def __init__(self, status: RunStatus) -> None:
        self.status = status
        self.calls: list[tuple[object, ...]] = []
        self.waiting_seen: object = None
        self.interrupt = False
        self.answer = _REVIEW

    def propose(
        self,
        stage_id: str,
        plan_path: str,
        plan: str,
        *,
        accepted: Sequence[str] = (),
    ) -> Proposal:
        self.calls.append(('propose', stage_id, plan_path, plan,
                           tuple(accepted)))
        return _PROPOSAL

    def wait(self, proposal: Proposal, plan: str) -> Review:
        self.calls.append(('wait', proposal.number, plan))
        self.waiting_seen = self.status.record['awaiting_approval']
        if self.interrupt:
            raise KeyboardInterrupt
        return self.answer

    def close(self, proposal: Proposal, review: Review) -> None:
        self.calls.append(('close', proposal.number, review.id))


class _Check:
    """Reads a recorded approval back, as told to."""

    def __init__(self) -> None:
        self.reason: str | None = None
        self.asked: list[tuple[ApprovedPlan, str, str]] = []

    def why_not(
        self, approved: ApprovedPlan, plan_path: str, plan: str
    ) -> str | None:
        self.asked.append((approved, plan_path, plan))
        return self.reason


class _Sessions:
    """The planner session's notices."""

    def __init__(self) -> None:
        self.notices: list[tuple[str, str, str]] = []

    def post_notice(
        self, session_id: str, headline: str, details: str = ''
    ) -> bool:
        self.notices.append((session_id, headline, details))
        return True


class _GateCase(unittest.TestCase):
    def setUp(self) -> None:
        self.status = RunStatus(None, run_id='r1', pipeline='app')
        self.pull = _Pull(self.status)
        self.sessions = _Sessions()
        self.said: list[str] = []
        self.check = _Check()
        self.gate = GitHubGate(
            self.pull,
            approver=1001,
            check=self.check,
            sessions=self.sessions,
            status=self.status,
            echo=self.said.append,
        )

    def approve(
        self, accepted: Sequence[str] = ()
    ) -> ApprovedPlan | ChangesAsked:
        return self.gate.approve(
            'sess-1', 'plan', 'docs/plans/p.md', 'THE PLAN',
            accepted=accepted,
        )


class TestTheGate(_GateCase):
    def test_it_proposes_waits_then_closes(self) -> None:
        self.approve(['check: a claim'])
        self.assertEqual(
            self.pull.calls,
            [
                ('propose', 'plan', 'docs/plans/p.md', 'THE PLAN',
                 ('check: a claim',)),
                ('wait', 7, 'THE PLAN'),
                ('close', 7, 9),
            ],
        )

    def test_the_run_is_recorded_waiting_meanwhile(self) -> None:
        self.approve()
        self.assertTrue(self.pull.waiting_seen)

    def test_the_record_names_the_pull_request(self) -> None:
        self.approve()
        self.assertEqual(self.status.record['plan_pull'], _PR)

    def test_the_wait_ends_with_the_approval(self) -> None:
        self.approve()
        self.assertFalse(self.status.record['awaiting_approval'])

    def test_ctrl_c_ends_the_wait_and_closes_nothing(self) -> None:
        self.pull.interrupt = True
        with self.assertRaises(KeyboardInterrupt):
            self.approve()
        self.assertEqual(
            (self.status.record['awaiting_approval'],
             [c[0] for c in self.pull.calls]),
            (False, ['propose', 'wait']),
        )

    def test_the_session_is_told_where_to_approve(self) -> None:
        self.approve()
        session, headline, details = self.sessions.notices[0]
        self.assertEqual(
            (session, 'GitHub' in headline, _PR in details),
            ('sess-1', True, True),
        )

    def test_every_headline_fits_the_collapsed_card(self) -> None:
        self.approve()
        for _s, headline, _d in self.sessions.notices:
            with self.subTest(headline=headline):
                self.assertLessEqual(len(headline), 80)

    def test_the_session_is_told_the_review(self) -> None:
        self.approve()
        self.assertIn(_REVIEW.html_url, self.sessions.notices[-1][2])

    def test_the_console_names_the_pull_and_the_review(self) -> None:
        self.approve()
        said = '\n'.join(self.said)
        self.assertEqual(
            (_PR in said, _REVIEW.html_url in said), (True, True)
        )


class TestARequestForChanges(_GateCase):
    def setUp(self) -> None:
        super().setUp()
        self.pull.answer = _REVIEW.model_copy(update={
            'state': 'CHANGES_REQUESTED', 'body': 'Split section 2.',
        })

    def test_what_the_approver_wrote_is_returned(self) -> None:
        self.assertEqual(self.approve(), ChangesAsked('Split section 2.'))

    def test_the_pull_request_stays_open(self) -> None:
        self.approve()
        self.assertNotIn('close', [c[0] for c in self.pull.calls])

    def test_the_wait_ends(self) -> None:
        self.approve()
        self.assertFalse(self.status.record['awaiting_approval'])

    def test_the_session_is_told_planning_reopens(self) -> None:
        self.approve()
        headline = self.sessions.notices[-1][1]
        self.assertEqual(
            ('Changes requested' in headline, len(headline) <= 80),
            (True, True),
        )


class TestAnApprovalSaysWhereItIs(_GateCase):
    def test_the_review_pull_commit_and_approver(self) -> None:
        self.assertEqual(self.approve(), _APPROVED)


class TestAResumeChecksTheApprovalAgain(_GateCase):
    def confirm(self, approved: ApprovedPlan = _APPROVED) -> None:
        self.gate.confirm('plan', approved, 'docs/plans/p.md', 'THE PLAN')

    def test_one_that_still_holds_passes(self) -> None:
        self.confirm()
        self.assertEqual(
            self.check.asked, [(_APPROVED, 'docs/plans/p.md', 'THE PLAN')]
        )

    def test_the_console_names_it(self) -> None:
        self.confirm()
        self.assertIn(_APPROVED.url, '\n'.join(self.said))

    def test_another_approvers_is_refused_unread(self) -> None:
        other = _APPROVED.model_copy(update={'approver': 2002})
        with self.assertRaisesRegex(PipelineRunError, '2002'):
            self.confirm(other)
        self.assertEqual(self.check.asked, [])

    def test_one_that_no_longer_holds_is_refused_with_why(self) -> None:
        self.check.reason = 'it was dismissed'
        with self.assertRaisesRegex(PipelineRunError, 'it was dismissed'):
            self.confirm()


class TestTheTokenCheck(unittest.TestCase):
    """The publish token must not act as the approver."""

    def check(self, answer: str | Exception) -> None:
        def run(cmd: list[str]) -> str:
            self.asked = cmd
            if isinstance(answer, Exception):
                raise answer
            return answer

        refuse_approver_token(run, 1001)

    def test_another_account_passes(self) -> None:
        self.check('2002\n')

    def test_it_asks_github_whose_token_it_is(self) -> None:
        self.check('2002\n')
        self.assertEqual(self.asked, ['gh', 'api', 'user', '--jq', '.id'])

    def test_the_approvers_own_token_refuses(self) -> None:
        with self.assertRaisesRegex(click.ClickException, 'approver'):
            self.check('1001\n')

    def test_a_failed_read_refuses(self) -> None:
        with self.assertRaisesRegex(click.ClickException, 'cannot tell'):
            self.check(click.ClickException('HTTP 401'))

    def test_an_unreadable_answer_refuses(self) -> None:
        for answer in ('', 'null', '-1001', '1001x', '{"id": 1001}'):
            with (
                self.subTest(answer=answer),
                self.assertRaisesRegex(click.ClickException, 'cannot tell'),
            ):
                self.check(answer)


if __name__ == '__main__':
    unittest.main()
