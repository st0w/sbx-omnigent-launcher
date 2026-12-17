"""A resumed run checks its finished plans' approvals on GitHub again.

Run: python -m unittest tests.test_plan_resumed
"""

from __future__ import annotations

import base64
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import click

from sbx_omnigent.pipeline.load import load_pipeline
from sbx_omnigent.pipeline.model import PipelineConfig
from sbx_omnigent.runner.errors import PipelineRunError
from sbx_omnigent.runner.plan_approval.approved import ApprovedPlan
from sbx_omnigent.runner.plan_approval.github_review import (
    Review,
    still_approved,
)
from sbx_omnigent.runner.plan_approval.resumed import (
    ApprovalCheck,
    ResumedPlan,
    confirm_resumed,
    resumed_plans,
)
from sbx_omnigent.runner.records.results import NodeResult

_COMMIT = 'a' * 40
_APPROVED = ApprovedPlan(
    review=9, url='https://github.com/o/r/pull/7#pullrequestreview-9',
    pull=7, commit=_COMMIT, approver=1001,
)


def _review(
    review: int = 9,
    *,
    user: int = 1001,
    state: str = 'APPROVED',
    commit: str = _COMMIT,
) -> Review:
    return Review.model_validate({
        'id': review, 'user': {'id': user, 'login': 'someone'},
        'state': state, 'commit_id': commit,
        'html_url': f'https://github.com/o/r/pull/7#pullrequestreview-{review}',
    })


def _file(text: str) -> str:
    return json.dumps({
        'type': 'file', 'encoding': 'base64',
        'content': base64.b64encode(text.encode()).decode(),
    })


class TestStillApproved(unittest.TestCase):
    def reason(
        self, reviews: list[Review], plan_file: bytes | None = b'THE PLAN'
    ) -> str | None:
        return still_approved(
            reviews=reviews, plan_file=plan_file, review=9,
            approver=1001, commit=_COMMIT, plan='THE PLAN',
        )

    def test_the_approval_as_recorded_holds(self) -> None:
        self.assertIsNone(self.reason([_review()]))

    def test_a_comment_after_it_changes_nothing(self) -> None:
        self.assertIsNone(
            self.reason([_review(), _review(10, state='COMMENTED')])
        )

    def test_someone_elses_review_after_it_changes_nothing(self) -> None:
        self.assertIsNone(self.reason([
            _review(), _review(10, user=2002, state='CHANGES_REQUESTED'),
        ]))

    def test_changes_requested_after_it_withdraw_it(self) -> None:
        self.assertIn('not the approval recorded', self.reason([
            _review(), _review(10, state='CHANGES_REQUESTED'),
        ]))

    def test_a_dismissed_approval_does_not_hold(self) -> None:
        self.assertIn(
            'no longer approves', self.reason([_review(state='DISMISSED')])
        )

    def test_an_approval_of_another_commit_does_not_hold(self) -> None:
        self.assertIn(
            'no longer approves', self.reason([_review(commit='b' * 40)])
        )

    def test_another_review_of_the_approver_does_not_hold(self) -> None:
        self.assertIn('not the approval recorded', self.reason([_review(11)]))

    def test_no_review_at_all_does_not_hold(self) -> None:
        self.assertIn('not the approval recorded', self.reason([]))

    def test_a_plan_file_that_differs_does_not_hold(self) -> None:
        self.assertIn(
            'not the plan', self.reason([_review()], b'ANOTHER PLAN')
        )

    def test_no_plan_file_does_not_hold(self) -> None:
        self.assertIn('not the plan', self.reason([_review()], None))


class TestReadingItBack(unittest.TestCase):
    def setUp(self) -> None:
        self.answers: dict[str, str | Exception] = {
            'reviews': _review().model_dump_json(),
            'contents': _file('THE PLAN'),
        }
        self.asked: list[list[str]] = []

    def run_publish(self, cmd: list[str]) -> str:
        self.asked.append(cmd)
        kind = 'reviews' if 'reviews' in cmd[-1] else 'contents'
        answer = self.answers[kind]
        if isinstance(answer, Exception):
            raise answer
        return answer

    def why_not(self) -> str | None:
        check = ApprovalCheck(self.run_publish, slug='o/r')
        return check.why_not(_APPROVED, 'docs/plans/p q.md', 'THE PLAN')

    def test_it_holds(self) -> None:
        self.assertIsNone(self.why_not())

    def test_it_reads_the_pull_requests_reviews_and_the_plan_there(
        self,
    ) -> None:
        self.why_not()
        self.assertEqual([cmd[-1] for cmd in self.asked], [
            'repos/o/r/pulls/7/reviews',
            f'repos/o/r/contents/docs/plans/p%20q.md?ref={_COMMIT}',
        ])

    def test_a_failed_read_does_not_hold(self) -> None:
        self.answers['reviews'] = click.ClickException('HTTP 502')
        self.assertIn('HTTP 502', self.why_not() or '')

    def test_an_unreadable_answer_does_not_hold(self) -> None:
        self.answers['reviews'] = '{"id": "nine"}'
        self.assertIn('cannot read', self.why_not() or '')

    def test_a_changed_plan_does_not_hold(self) -> None:
        self.answers['contents'] = _file('ANOTHER PLAN')
        self.assertIn('not the plan', self.why_not() or '')


_PIPELINE = """\
name: app
repo: ./proj
task: |
  add parse_ports
{subtasks}agents:
  plan: {{template: planner}}
  build: {{template: coder}}
stages:
  - {{id: plan, run: plan}}
  - {{id: build, run: build, write: true, needs: [plan]}}
"""

_MODULES = (
    'subtasks:\n'
    '  - {id: m0, title: core}\n'
    '  - {id: m1, title: storage}\n'
)


class TestWhichPlansAreChecked(unittest.TestCase):
    def config(self, *, modules: bool) -> PipelineConfig:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / 'pipeline.yaml'
        path.write_text(
            _PIPELINE.format(subtasks=_MODULES if modules else ''),
            encoding='utf-8',
        )
        return load_pipeline(path)

    def test_a_finished_plan_is(self) -> None:
        self.assertEqual(
            resumed_plans(
                self.config(modules=False), completed={'plan'}, published=set()
            ),
            [ResumedPlan('plan', 'docs/plans/app.md')],
        )

    def test_a_plan_not_finished_is_not(self) -> None:
        self.assertEqual(
            resumed_plans(
                self.config(modules=False), completed=set(), published=set()
            ),
            [],
        )

    def test_a_modules_plan_is_until_it_is_published(self) -> None:
        self.assertEqual(
            resumed_plans(
                self.config(modules=True),
                completed={'m0-plan', 'm1-plan'},
                published={'m0'},
            ),
            [ResumedPlan('m1-plan', 'docs/plans/app-m1.md')],
        )


class TestTheResumeIsRefused(unittest.TestCase):
    def setUp(self) -> None:
        self.gate = mock.Mock(name='gate')
        self.plans = [ResumedPlan('plan', 'docs/plans/app.md')]
        self.nodes = {'plan': NodeResult('plan', 'reader', output='THE PLAN')}

    def confirm(self, approvals: dict[str, ApprovedPlan]) -> None:
        confirm_resumed(
            self.gate, self.plans, approvals=approvals, nodes=self.nodes
        )

    def test_the_gate_checks_each_plan_with_its_approval(self) -> None:
        self.confirm({'plan': _APPROVED})
        self.gate.confirm.assert_called_once_with(
            'plan', _APPROVED, 'docs/plans/app.md', 'THE PLAN'
        )

    def test_a_plan_with_no_approval_recorded_is_refused(self) -> None:
        with self.assertRaisesRegex(PipelineRunError, 'fresh run'):
            self.confirm({})
        self.gate.confirm.assert_not_called()

    def test_a_plan_whose_node_is_gone_is_refused(self) -> None:
        self.nodes = {}
        with self.assertRaises(PipelineRunError):
            self.confirm({'plan': _APPROVED})

    def test_the_gates_refusal_stops_the_resume(self) -> None:
        self.gate.confirm.side_effect = PipelineRunError('withdrawn')
        with self.assertRaisesRegex(PipelineRunError, 'withdrawn'):
            self.confirm({'plan': _APPROVED})


if __name__ == '__main__':
    unittest.main()
