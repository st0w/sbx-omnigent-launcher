"""The pull request a final plan is approved on.

Run: python -m unittest tests.test_plan_pull
"""

from __future__ import annotations

import base64
import json
import os
import tempfile
import unittest

import click

from sbx_omnigent.runner.plan_approval.plan_pull import PlanPull, Proposal

_URL = 'https://github.com/o/r'
_PR = 'https://github.com/o/r/pull/7'
_APPROVER = 1001
_PLAN = '# Plan\n\nBuild the thing.\n'


class _FakeRepo:
    """The run's repositories, with GitHub answering from a script."""

    def __init__(self, root: str) -> None:
        self.root = root
        self.created: list[tuple[str, str | None, bool]] = []
        self.open_pulls = '[]'
        self.commits: list[tuple[str, str | None]] = []
        self.published: list[tuple[str | None, bool, bool, str]] = []
        self.gh: list[list[str]] = []
        self.files: dict[str, str] = {}
        self.tips = iter(['a' * 40, 'b' * 40, 'c' * 40])
        self.tip = ''
        self.state = 'open'
        self.reviews: list[dict[str, object]] = []
        self.on_github = _PLAN
        self.fail_reads = 0
        #: Where the push moves the branch: a merge of the base's tip,
        #: made when the base changed its workflows.
        self.tip_after_push: str | None = None
        #: Where GitHub says the plan branch is; ``None`` is the tip.
        self.ref_tip: str | None = None
        #: Calls GitHub refuses: ``'close'``, ``'ref'``, ``'delete'``.
        self.refuse: set[str] = set()

    def node_worktree_path(self, run_id: str, node_id: str) -> str:
        return os.path.join(self.root, run_id, node_id)

    def create_node_worktree(
        self,
        run_id: str,
        node_id: str,
        *,
        from_node: str | None = None,
        base_branch: str | None = None,
        replace: bool = False,
    ) -> str:
        self.created.append((node_id, base_branch, replace))
        path = self.node_worktree_path(run_id, node_id)
        os.makedirs(path)
        return path

    def write_tracked_file(self, path: str, relpath: str, text: str) -> None:
        self.files[relpath] = text

    def commit_node(
        self,
        run_id: str,
        node_id: str,
        *,
        message: str,
        author: str | None = None,
        committer_name: str = 'c',
        committer_email: str = 'c@x',
    ) -> bool:
        self.commits.append((node_id, author))
        self.tip = next(self.tips)
        return True

    def hub_branch_tip(self, run_id: str, node_id: str) -> str | None:
        return self.tip or None

    def publish_node(
        self,
        run_id: str,
        node_id: str,
        repo_url: str,
        *,
        title: str,
        body: str,
        base_branch: str | None = None,
        remote_branch: str | None = None,
        draft: bool = True,
        open_pr: bool = True,
    ) -> str:
        self.published.append((remote_branch, open_pr, draft, body))
        if self.tip_after_push is not None:
            self.tip = self.tip_after_push
        return f'{_PR}\n' if open_pr else 'Pushed.'

    def run_publish(self, cmd: list[str]) -> str:
        self.gh.append(cmd)
        if cmd[2] == '--method':
            call = {'PATCH': 'close', 'DELETE': 'delete'}.get(cmd[3])
            if call in self.refuse:
                raise click.ClickException('HTTP 403')
            return ''
        if '/git/ref/heads/' in cmd[2]:
            if 'ref' in self.refuse:
                raise click.ClickException('HTTP 404')
            return f'{self.ref_tip or self.tip}\n'
        if self.fail_reads:
            self.fail_reads -= 1
            raise click.ClickException('HTTP 502')
        if '?head=' in cmd[-1]:
            return self.open_pulls
        if cmd[-1].endswith('/reviews'):
            return ''.join(json.dumps(r) + '\n' for r in self.reviews)
        if '/contents/' in cmd[-1]:
            content = base64.encodebytes(self.on_github.encode())
            return json.dumps({
                'type': 'file', 'encoding': 'base64',
                'content': content.decode(),
            })
        return json.dumps({'state': self.state, 'head': {'sha': self.tip}})


def _approval(commit: str, user: int = _APPROVER) -> dict[str, object]:
    """:returns: An approving review of *commit*."""
    return {
        'id': 9, 'user': {'id': user, 'login': 'someone'},
        'state': 'APPROVED', 'commit_id': commit,
        'html_url': f'{_PR}#pullrequestreview-9', 'body': '',
    }


class _Case(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = _FakeRepo(tmp.name)
        self.said: list[str] = []
        self.sleeps = 0
        self.pull = PlanPull(
            self.repo,
            run_id='r1',
            repo_url=_URL,
            base_branch='main',
            approver=_APPROVER,
            sleep=self._sleep,
            echo=self.said.append,
        )

    def _sleep(self, _seconds: float) -> None:
        self.sleeps += 1
        if self.sleeps > 5:
            raise AssertionError('waited without end')

    def propose(
        self, plan: str = _PLAN, accepted: tuple[str, ...] = ()
    ) -> Proposal:
        return self.pull.propose(
            'plan', 'docs/plans/p.md', plan, accepted=accepted
        )



class TestProposing(_Case):
    def test_the_plan_is_committed_at_its_path(self) -> None:
        self.propose()
        self.assertEqual(self.repo.files, {'docs/plans/p.md': _PLAN})

    def test_it_is_cut_from_the_base_branch(self) -> None:
        self.propose()
        self.assertEqual(
            [c[:2] for c in self.repo.created], [('plan-approval', 'main')]
        )

    def test_a_branch_left_by_an_earlier_attempt_is_built_on(self) -> None:
        self.propose()
        self.assertTrue(self.repo.created[0][2])

    def test_the_commit_is_the_planners_not_a_persons(self) -> None:
        self.propose()
        self.assertEqual(
            self.repo.commits,
            [('plan-approval', 'planner <planner@pipeline.local>')],
        )

    def test_it_opens_a_ready_pull_request_on_its_own_branch(self) -> None:
        self.propose()
        branch, open_pr, draft, _body = self.repo.published[0]
        self.assertEqual(
            (branch, open_pr, draft), ('plan/r1/plan', True, False)
        )

    def test_the_proposal_names_the_pull_and_commit(self) -> None:
        self.assertEqual(
            self.propose(),
            Proposal(
                url=_PR, number=7, commit='a' * 40, path='docs/plans/p.md',
                branch='plan/r1/plan',
            ),
        )

    def test_the_proposal_names_its_branch(self) -> None:
        self.assertEqual(self.propose().branch, 'plan/r1/plan')

    def test_the_commit_is_the_one_pushed_after_a_base_merge(self) -> None:
        self.repo.tip_after_push = 'd' * 40
        self.assertEqual(self.propose().commit, 'd' * 40)

    def test_a_changed_plan_goes_onto_the_same_pull(self) -> None:
        self.propose()
        second = self.propose('# Plan\n\nChanged.\n')
        self.assertEqual(
            (
                [p[1] for p in self.repo.published],
                len(self.repo.created),
                second.number,
                second.commit,
            ),
            ([True, False], 1, 7, 'b' * 40),
        )

    def test_accepted_disputes_are_listed_on_the_pull(self) -> None:
        self.propose(accepted=('the schema has no such column',))
        self.assertIn(
            '- the schema has no such column', self.repo.published[0][3]
        )

    def test_no_disputes_lists_none(self) -> None:
        self.propose()
        self.assertNotIn('disputes', self.repo.published[0][3])


class TestResuming(_Case):
    """A resumed run finds its plan pull request instead of a second."""

    def test_it_asks_for_the_plan_branchs_open_pull(self) -> None:
        self.propose()
        self.assertIn(
            'repos/o/r/pulls?head=o:plan/r1/plan&state=open',
            [c[-1] for c in self.repo.gh],
        )

    def test_an_open_pull_is_pushed_to_not_opened_again(self) -> None:
        self.repo.open_pulls = json.dumps(
            [{'number': 7, 'html_url': _PR}]
        )
        proposal = self.propose()
        self.assertEqual(
            ([p[1] for p in self.repo.published], proposal.url),
            ([False], _PR),
        )

    def test_it_asks_once_per_stage(self) -> None:
        self.propose()
        self.propose('# Plan\n\nChanged.\n')
        asks = [c for c in self.repo.gh if '?head=' in c[-1]]
        self.assertEqual(len(asks), 1)

    def test_an_unreadable_answer_refuses(self) -> None:
        self.repo.open_pulls = 'HTTP 502'
        with self.assertRaisesRegex(click.ClickException, 'cannot tell'):
            self.propose()
        self.assertEqual(self.repo.published, [])

    def test_two_open_pulls_refuse(self) -> None:
        self.repo.open_pulls = json.dumps([
            {'number': 7, 'html_url': _PR},
            {'number': 8, 'html_url': f'{_URL}/pull/8'},
        ])
        with self.assertRaisesRegex(click.ClickException, 'two'):
            self.propose()


class TestWaiting(_Case):
    def test_the_approvers_approval_is_returned(self) -> None:
        proposal = self.propose()
        self.repo.reviews = [_approval(proposal.commit)]
        self.assertEqual(self.pull.wait(proposal, _PLAN).id, 9)

    def test_it_waits_until_the_approval_comes(self) -> None:
        proposal = self.propose()
        sleep = self.pull._sleep

        def approve_later(seconds: float) -> None:
            sleep(seconds)
            if self.sleeps == 2:
                self.repo.reviews = [_approval(proposal.commit)]

        self.pull._sleep = approve_later
        self.pull.wait(proposal, _PLAN)
        self.assertEqual(self.sleeps, 2)

    def test_a_failed_read_is_said_once_and_tried_again(self) -> None:
        proposal = self.propose()
        self.repo.reviews = [_approval(proposal.commit)]
        self.repo.fail_reads = 2
        self.pull.wait(proposal, _PLAN)
        self.assertEqual(len(self.said), 1)

    def test_a_request_for_changes_is_returned(self) -> None:
        proposal = self.propose()
        self.repo.reviews = [
            {**_approval(proposal.commit), 'state': 'CHANGES_REQUESTED'}
        ]
        self.assertEqual(
            self.pull.wait(proposal, _PLAN).state, 'CHANGES_REQUESTED'
        )

    def test_another_accounts_approval_never_returns(self) -> None:
        proposal = self.propose()
        self.repo.reviews = [_approval(proposal.commit, user=2002)]
        with self.assertRaisesRegex(AssertionError, 'without end'):
            self.pull.wait(proposal, _PLAN)

    def test_a_file_that_differs_on_github_never_returns(self) -> None:
        proposal = self.propose()
        self.repo.reviews = [_approval(proposal.commit)]
        self.repo.on_github = '# Plan\n\nOther.\n'
        with self.assertRaisesRegex(AssertionError, 'without end'):
            self.pull.wait(proposal, _PLAN)
        self.assertIn('not the final plan', self.said[0])

    def test_the_file_is_read_at_the_approved_commit(self) -> None:
        proposal = self.propose()
        self.repo.reviews = [_approval(proposal.commit)]
        self.pull.wait(proposal, _PLAN)
        reads = [c[-1] for c in self.repo.gh]
        self.assertIn(
            f'repos/o/r/contents/docs/plans/p.md?ref={"a" * 40}', reads
        )


class TestClosing(_Case):
    def close(self) -> None:
        proposal = self.propose()
        self.repo.reviews = [_approval(proposal.commit)]
        review = self.pull.wait(proposal, _PLAN)
        self.pull.close(proposal, review)

    def writes(self) -> list[tuple[str, str]]:
        return [
            (w[3], w[4]) for w in self.repo.gh if '--method' in w
        ]

    def test_it_comments_closes_then_deletes_the_branch(self) -> None:
        self.close()
        self.assertEqual(
            self.writes(),
            [('POST', 'repos/o/r/issues/7/comments'),
             ('PATCH', 'repos/o/r/pulls/7'),
             ('DELETE', 'repos/o/r/git/refs/heads/plan/r1/plan')],
        )

    def test_the_comment_links_the_review(self) -> None:
        self.close()
        comment = next(c for c in self.repo.gh if '--method' in c)
        self.assertTrue(comment[-1].startswith('body=Approved in'))

    def test_a_branch_that_moved_after_the_approval_is_left(self) -> None:
        self.repo.ref_tip = 'f' * 40
        self.close()
        self.assertNotIn('DELETE', [m for m, _path in self.writes()])
        self.assertIn('left plan/r1/plan', self.said[-1])

    def test_a_branch_that_cannot_be_read_is_left(self) -> None:
        self.repo.refuse = {'ref'}
        self.close()
        self.assertNotIn('DELETE', [m for m, _path in self.writes()])
        self.assertIn('HTTP 404', self.said[-1])

    def test_a_close_that_fails_deletes_nothing(self) -> None:
        self.repo.refuse = {'close'}
        self.close()
        self.assertNotIn('DELETE', [m for m, _path in self.writes()])

    def test_a_delete_that_fails_is_said_and_raises_nothing(self) -> None:
        self.repo.refuse = {'delete'}
        self.close()
        self.assertIn('HTTP 403', self.said[-1])

    def test_a_deleted_branch_is_said(self) -> None:
        self.close()
        self.assertIn('deleted plan/r1/plan', self.said[-1])


if __name__ == '__main__':
    unittest.main()
