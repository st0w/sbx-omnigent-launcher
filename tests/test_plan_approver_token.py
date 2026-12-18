"""The publish token must never act as the plan's approver.

Run: python -m unittest tests.test_plan_approver_token
"""

from __future__ import annotations

import unittest

import click

from sbx_omnigent.runner.plan_approval.approver_token import (
    refuse_approver_token,
)

_USER = ['gh', 'api', 'user', '--jq', '.id']
_INSTALLATION = [
    'gh', 'api', 'installation/repositories', '--jq', '.total_count',
]


class _TokenCase(unittest.TestCase):
    def check(self, answers: dict[str, str | Exception]) -> None:
        """
        Run the check against GitHub's *answers*, by endpoint.

        :param answers: What ``user`` and ``installation`` answer; an
            endpoint not listed fails as GitHub fails it.
        """
        self.asked: list[list[str]] = []

        def run(cmd: list[str]) -> str:
            self.asked.append(cmd)
            key = 'user' if cmd == _USER else 'installation'
            answer = answers.get(
                key, click.ClickException('HTTP 403: not accessible')
            )
            if isinstance(answer, Exception):
                raise answer
            return answer

        refuse_approver_token(run, 1001)


class TestAUserToken(_TokenCase):
    def test_another_account_passes(self) -> None:
        self.check({'user': '2002\n'})

    def test_it_asks_github_whose_token_it_is(self) -> None:
        self.check({'user': '2002\n'})
        self.assertEqual(self.asked, [_USER])

    def test_the_approvers_own_token_refuses(self) -> None:
        with self.assertRaisesRegex(click.ClickException, 'approver'):
            self.check({'user': '1001\n'})

    def test_an_unreadable_answer_refuses(self) -> None:
        for answer in ('', 'null', '-1001', '1001x', '{"id": 1001}'):
            with (
                self.subTest(answer=answer),
                self.assertRaisesRegex(click.ClickException, 'cannot tell'),
            ):
                self.check({'user': answer})

    def test_a_user_token_is_checked_even_if_it_lists_repos(self) -> None:
        with self.assertRaisesRegex(click.ClickException, 'approver'):
            self.check({'user': '1001\n', 'installation': '3\n'})


class TestAnAppToken(_TokenCase):
    def test_an_installation_token_passes(self) -> None:
        self.check({'installation': '3\n'})

    def test_it_is_asked_only_once_no_user_answers(self) -> None:
        self.check({'installation': '0\n'})
        self.assertEqual(self.asked, [_USER, _INSTALLATION])


class TestNeither(_TokenCase):
    def test_a_token_that_answers_neither_refuses(self) -> None:
        with self.assertRaisesRegex(click.ClickException, 'cannot tell'):
            self.check({})

    def test_the_failures_are_named(self) -> None:
        with self.assertRaisesRegex(click.ClickException, 'HTTP 403'):
            self.check({})

    def test_an_unreadable_installation_answer_refuses(self) -> None:
        for answer in ('', 'null', '-1', 'x3'):
            with (
                self.subTest(answer=answer),
                self.assertRaisesRegex(click.ClickException, 'cannot tell'),
            ):
                self.check({'installation': answer})


if __name__ == '__main__':
    unittest.main()
