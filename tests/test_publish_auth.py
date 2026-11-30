"""Publishing with the pipeline's own token: auth, redaction, retry.

Run: python -m unittest tests.test_publish_auth
"""

from __future__ import annotations

import unittest

from sbx_omnigent.publish_auth import (
    looks_like_auth_failure,
    redact,
    with_token_helper,
)

_PUSH = ['git', '-C', '/hub', 'push', 'https://github.com/o/r', 'a:b']


class TestTheTokenHelper(unittest.TestCase):
    """git never reads GH_TOKEN, so a push gets a helper that does."""

    def test_a_push_gets_the_helper_before_its_subcommand(self) -> None:
        self.assertEqual(
            with_token_helper(_PUSH),
            ['git', '-c', 'credential.helper=',
             '-c',
             'credential.https://github.com.helper=!gh auth git-credential',
             '-C', '/hub', 'push', 'https://github.com/o/r', 'a:b'],
        )

    def test_the_hosts_helpers_are_cleared_first(self) -> None:
        helpers = [
            arg for arg in with_token_helper(_PUSH) if 'helper=' in arg
        ]
        self.assertEqual(helpers[0], 'credential.helper=')

    def test_the_token_is_offered_only_to_github(self) -> None:
        answering = [
            arg for arg in with_token_helper(_PUSH)
            if arg.endswith('git-credential')
        ]
        self.assertEqual(
            answering,
            ['credential.https://github.com.helper=!gh auth git-credential'],
        )

    def test_gh_reads_the_token_itself_and_is_unchanged(self) -> None:
        cmd = ['gh', 'pr', 'create', '-R', 'o/r']
        self.assertEqual(with_token_helper(cmd), cmd)

    def test_an_empty_command_is_unchanged(self) -> None:
        self.assertEqual(with_token_helper([]), [])

    def test_the_command_passed_in_is_not_changed(self) -> None:
        cmd = list(_PUSH)
        with_token_helper(cmd)
        self.assertEqual(cmd, _PUSH)


class TestRedaction(unittest.TestCase):
    def test_every_occurrence_is_blanked(self) -> None:
        self.assertEqual(redact('a tok b tok', 'tok'), 'a *** b ***')

    def test_no_secret_changes_nothing(self) -> None:
        for secret in (None, ''):
            with self.subTest(secret=secret):
                self.assertEqual(redact('a tok', secret), 'a tok')


class TestAuthFailureDetection(unittest.TestCase):
    """
    Only a REJECTED CREDENTIAL earns a re-read and a retry.

    A repository failure retried with a different token is a failing
    command run twice; the point of matching narrowly is that it stays
    one.
    """

    def test_the_live_failure_is_recognised(self) -> None:
        # Verbatim from the run that lost a module's pull request.
        self.assertTrue(
            looks_like_auth_failure(
                'remote: Invalid username or token. Password '
                'authentication is not supported for Git operations.\n'
                "fatal: Authentication failed for "
                "'https://github.com/org/repo/'"
            )
        )

    def test_gh_api_credential_failures_are_recognised(self) -> None:
        for text in ('HTTP 401: Bad credentials',
                     'gh: This API operation requires authentication',
                     'fatal: could not read Username for https://...'):
            with self.subTest(text=text):
                self.assertTrue(looks_like_auth_failure(text))

    def test_repository_failures_are_NOT_recognised(self) -> None:
        for text in ('error: failed to push some refs (non-fast-forward)',
                     'GraphQL: Resource not accessible by integration',
                     'remote: Repository not found.',
                     'protected branch hook declined',
                     ''):
            with self.subTest(text=text):
                self.assertFalse(looks_like_auth_failure(text))


if __name__ == '__main__':
    unittest.main()
