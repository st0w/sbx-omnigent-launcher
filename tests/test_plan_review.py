"""Whether a GitHub review approves the final plan.

Run: python -m unittest tests.test_plan_review
"""

from __future__ import annotations

import base64
import json
import unittest

from sbx_omnigent.runner.plan_approval.github_review import (
    OpenPull,
    PlanPull,
    Review,
    parse_open_pulls,
    parse_plan_file,
    parse_pull,
    parse_reviews,
    verdict,
)

_APPROVER = 1001
_OTHER = 2002
_HEAD = 'a' * 40
_OLD = 'b' * 40
_PLAN = '# Plan\n\nBuild the thing.\n'


def _review(
    user: int | None = _APPROVER,
    state: str = 'APPROVED',
    commit: str | None = _HEAD,
    number: int = 1,
) -> dict[str, object]:
    """:returns: A review as GitHub's API gives one."""
    return {
        'id': number,
        'user': None if user is None else {'id': user, 'login': f'u{user}'},
        'state': state,
        'commit_id': commit,
        'html_url': f'https://github.com/o/r/pull/7#pullrequestreview-{number}',
        'body': '',
        'submitted_at': '2026-12-17T10:00:00Z',
    }


def _lines(*reviews: dict[str, object]) -> str:
    """:returns: Reviews as ``gh api --paginate --jq '.[]'`` prints."""
    return ''.join(json.dumps(r) + '\n' for r in reviews)


def _reviews(*reviews: dict[str, object]) -> list[Review]:
    """:returns: The reviews, read."""
    read = parse_reviews(_lines(*reviews))
    assert read is not None
    return read


def _pull(state: str = 'open', head: str = _HEAD) -> PlanPull:
    """:returns: The plan pull request, read."""
    read = parse_pull(json.dumps({
        'number': 7, 'state': state, 'head': {'sha': head, 'ref': 'p'},
    }))
    assert read is not None
    return read


def _contents(text: str) -> str:
    """:returns: A file as GitHub's contents API gives one."""
    return json.dumps({
        'type': 'file',
        'encoding': 'base64',
        'content': base64.encodebytes(text.encode()).decode(),
        'sha': 'c' * 40,
    })


def _verdict(
    reviews: list[Review],
    *,
    pull: PlanPull | None = None,
    plan_file: bytes | None = _PLAN.encode(),
) -> Review | str | None:
    """:returns: The verdict's review, or its reason, or ``None``."""
    found = verdict(
        pull=pull or _pull(),
        reviews=reviews,
        plan_file=plan_file,
        approver=_APPROVER,
        commit=_HEAD,
        plan=_PLAN,
    )
    return found.review or found.reason


class TestReadingReviews(unittest.TestCase):
    def test_each_line_is_a_review(self) -> None:
        read = _reviews(_review(number=1), _review(number=2))
        self.assertEqual([r.id for r in read], [1, 2])

    def test_no_reviews_is_an_empty_list(self) -> None:
        self.assertEqual(parse_reviews(''), [])

    def test_a_deleted_user_reads_as_no_user(self) -> None:
        self.assertIsNone(_reviews(_review(user=None))[0].user)

    def test_a_null_body_reads_as_empty(self) -> None:
        raw = _review()
        raw['body'] = None
        self.assertEqual(_reviews(raw)[0].body, '')

    def test_not_json_is_unreadable(self) -> None:
        self.assertIsNone(parse_reviews('gh: rate limited\n'))

    def test_a_line_that_is_not_an_object_is_unreadable(self) -> None:
        self.assertIsNone(parse_reviews('[1]\n'))

    def test_a_user_id_that_is_a_string_is_unreadable(self) -> None:
        raw = _review()
        raw['user'] = {'id': str(_APPROVER), 'login': 'x'}
        self.assertIsNone(parse_reviews(_lines(raw)))

    def test_a_missing_state_is_unreadable(self) -> None:
        raw = _review()
        del raw['state']
        self.assertIsNone(parse_reviews(_lines(raw)))


class TestReadingThePull(unittest.TestCase):
    def test_its_state_and_head(self) -> None:
        self.assertEqual(
            (_pull().state, _pull().head.sha), ('open', _HEAD)
        )

    def test_a_head_that_is_not_a_commit_is_unreadable(self) -> None:
        self.assertIsNone(parse_pull(
            '{"state": "open", "head": {"sha": "main"}}'
        ))

    def test_not_an_object_is_unreadable(self) -> None:
        self.assertIsNone(parse_pull('[]'))


class TestReadingThePlanFile(unittest.TestCase):
    def test_its_bytes(self) -> None:
        self.assertEqual(
            parse_plan_file(_contents(_PLAN)), _PLAN.encode()
        )

    def test_a_folder_is_unreadable(self) -> None:
        self.assertIsNone(parse_plan_file('[{"type": "file"}]'))

    def test_a_link_is_unreadable(self) -> None:
        raw = json.loads(_contents(_PLAN))
        raw['type'] = 'symlink'
        self.assertIsNone(parse_plan_file(json.dumps(raw)))

    def test_content_that_is_not_base64_is_unreadable(self) -> None:
        raw = json.loads(_contents(_PLAN))
        raw['content'] = '!!not base64!!'
        self.assertIsNone(parse_plan_file(json.dumps(raw)))


class TestAnApproval(unittest.TestCase):
    def test_the_approvers_approval_of_the_commit_approves(self) -> None:
        review = _verdict(_reviews(_review()))
        self.assertIsInstance(review, Review)

    def test_it_is_the_approvers_latest_that_counts(self) -> None:
        review = _verdict(_reviews(
            _review(state='CHANGES_REQUESTED', number=1),
            _review(number=2),
        ))
        assert isinstance(review, Review)
        self.assertEqual(review.id, 2)

    def test_a_comment_after_the_approval_keeps_it(self) -> None:
        review = _verdict(_reviews(
            _review(number=1), _review(state='COMMENTED', number=2),
        ))
        assert isinstance(review, Review)
        self.assertEqual(review.id, 1)


class TestNoApproval(unittest.TestCase):
    """``None`` is still waiting; a reason says why it cannot count."""

    def test_no_review_waits(self) -> None:
        self.assertIsNone(_verdict([]))

    def test_another_accounts_approval_does_not_count(self) -> None:
        self.assertIsNone(_verdict(_reviews(_review(user=_OTHER))))

    def test_a_deleted_users_approval_does_not_count(self) -> None:
        self.assertIsNone(_verdict(_reviews(_review(user=None))))

    def test_a_comment_alone_does_not_count(self) -> None:
        self.assertIsNone(_verdict(_reviews(_review(state='COMMENTED'))))

    def test_a_pending_review_does_not_count(self) -> None:
        self.assertIsNone(_verdict(_reviews(_review(state='PENDING'))))

    def test_changes_requested_after_approval_withdraws_it(self) -> None:
        self.assertIsNone(_verdict(_reviews(
            _review(number=1),
            _review(state='CHANGES_REQUESTED', number=2),
        )))

    def test_a_dismissed_approval_does_not_count(self) -> None:
        self.assertIsNone(_verdict(_reviews(
            _review(number=1), _review(state='DISMISSED', number=2),
        )))

    def test_an_approval_of_an_earlier_commit_does_not_count(self) -> None:
        reason = _verdict(_reviews(_review(commit=_OLD)))
        assert isinstance(reason, str)
        self.assertIn('earlier commit', reason)

    def test_a_head_the_runner_did_not_push_refuses(self) -> None:
        reason = _verdict(_reviews(_review()), pull=_pull(head=_OLD))
        assert isinstance(reason, str)
        self.assertIn('did not push', reason)

    def test_a_closed_pull_refuses(self) -> None:
        reason = _verdict(_reviews(_review()), pull=_pull(state='closed'))
        assert isinstance(reason, str)
        self.assertIn('closed', reason)

    def test_a_plan_file_that_differs_refuses(self) -> None:
        reason = _verdict(
            _reviews(_review()), plan_file=b'# Plan\n\nOther.\n'
        )
        assert isinstance(reason, str)
        self.assertIn('not the final plan', reason)

    def test_a_missing_plan_file_refuses(self) -> None:
        reason = _verdict(_reviews(_review()), plan_file=None)
        assert isinstance(reason, str)
        self.assertIn('not the final plan', reason)


class TestARequestForChanges(unittest.TestCase):
    """The approver's request for changes reopens planning."""

    def changes(self, *reviews: dict[str, object]) -> Review | None:
        return verdict(
            pull=_pull(), reviews=_reviews(*reviews),
            plan_file=_PLAN.encode(), approver=_APPROVER, commit=_HEAD,
            plan=_PLAN,
        ).changes

    def test_one_on_the_commit_is_returned(self) -> None:
        found = self.changes(_review(state='CHANGES_REQUESTED', number=4))
        assert found is not None
        self.assertEqual(found.id, 4)

    def test_it_is_no_approval(self) -> None:
        found = verdict(
            pull=_pull(),
            reviews=_reviews(_review(state='CHANGES_REQUESTED')),
            plan_file=_PLAN.encode(), approver=_APPROVER, commit=_HEAD,
            plan=_PLAN,
        )
        self.assertIsNone(found.review)

    def test_one_on_an_earlier_commit_is_already_answered(self) -> None:
        self.assertIsNone(self.changes(
            _review(state='CHANGES_REQUESTED', commit=_OLD)
        ))

    def test_another_accounts_does_not_count(self) -> None:
        self.assertIsNone(self.changes(
            _review(state='CHANGES_REQUESTED', user=_OTHER)
        ))

    def test_an_approval_after_it_wins(self) -> None:
        self.assertIsNone(self.changes(
            _review(state='CHANGES_REQUESTED', number=1),
            _review(number=2),
        ))


class TestTheApprover(unittest.TestCase):
    def test_an_approver_that_is_not_a_positive_id_is_refused(self) -> None:
        for bad in (0, -1):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                verdict(
                    pull=_pull(), reviews=[], plan_file=None,
                    approver=bad, commit=_HEAD, plan=_PLAN,
                )


class TestReadingOpenPulls(unittest.TestCase):
    """The plan pull request a resumed run finds again."""

    def test_each_is_read(self) -> None:
        self.assertEqual(
            parse_open_pulls(
                '[{"number": 7, "html_url": "https://github.com/o/r/pull/7",'
                ' "state": "open"}]'
            ),
            [OpenPull(number=7, html_url='https://github.com/o/r/pull/7')],
        )

    def test_none_open_is_empty(self) -> None:
        self.assertEqual(parse_open_pulls('[]'), [])

    def test_unreadable_answers_are_none(self) -> None:
        for text in (
            'HTTP 502',
            '{"number": 7}',
            '[{"number": "7", "html_url": "u"}]',
            '[{"number": 0, "html_url": "u"}]',
            '[{"number": 7}]',
            '[7]',
        ):
            with self.subTest(text=text):
                self.assertIsNone(parse_open_pulls(text))


if __name__ == '__main__':
    unittest.main()
