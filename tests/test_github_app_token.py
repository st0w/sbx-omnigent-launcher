"""A GitHub App installation token, minted from the App's key.

Run: python -m unittest tests.test_github_app_token
"""

from __future__ import annotations

import base64
import json
import os
import subprocess
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

import click
from click.testing import CliRunner, Result

from sbx_omnigent import github_app_token
from sbx_omnigent.github_app_token import (
    PERMISSIONS,
    READ_PERMISSIONS,
    app_jwt,
    key_file,
    mint,
    openssl_sign,
    repo_names,
)

_NOW = 1_700_000_000.0
_TOKEN = 'ghs_example'


def _decoded(part: str) -> bytes:
    return base64.urlsafe_b64decode(part + '=' * (-len(part) % 4))


class _KeyCase(unittest.TestCase):
    """A throwaway RSA key, mode 0600, and a recorder for requests."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.key = self.dir / 'app.pem'
        subprocess.run(
            ['openssl', 'genrsa', '-out', str(self.key), '2048'],
            check=True, capture_output=True,
        )
        os.chmod(self.key, 0o600)
        self.sent: list[tuple[str, bytes, dict[str, str]]] = []
        self.answer: tuple[int, bytes] = (
            201, json.dumps({'token': _TOKEN, 'expires_at': 'x'}).encode()
        )

    def post(
        self, path: str, body: bytes, headers: dict[str, str]
    ) -> tuple[int, bytes]:
        self.sent.append((path, body, headers))
        return self.answer

    def mint(
        self,
        repos: tuple[str, ...] = (),
        permissions: dict[str, str] = PERMISSIONS,
    ) -> str:
        return mint(
            7, 42, self.key, repos=repos, permissions=permissions,
            clock=lambda: _NOW, post=self.post,
        )

    def permissions_sent(self) -> object:
        return json.loads(self.sent[0][1])['permissions']


class TestTheJwt(_KeyCase):
    def jwt(self) -> list[str]:
        return app_jwt(7, self.key, now=_NOW, sign=openssl_sign).split('.')

    def test_its_header(self) -> None:
        self.assertEqual(
            json.loads(_decoded(self.jwt()[0])),
            {'alg': 'RS256', 'typ': 'JWT'},
        )

    def test_its_claims(self) -> None:
        self.assertEqual(
            json.loads(_decoded(self.jwt()[1])),
            {'iat': int(_NOW) - 60, 'exp': int(_NOW) + 540, 'iss': '7'},
        )

    def test_its_signature_verifies_with_the_public_key(self) -> None:
        header, claims, signature = self.jwt()
        public = self.dir / 'app.pub'
        subprocess.run(
            ['openssl', 'rsa', '-in', str(self.key), '-pubout',
             '-out', str(public)],
            check=True, capture_output=True,
        )
        (self.dir / 'sig').write_bytes(_decoded(signature))
        verified = subprocess.run(
            ['openssl', 'dgst', '-sha256', '-verify', str(public),
             '-signature', str(self.dir / 'sig')],
            input=f'{header}.{claims}'.encode(), capture_output=True,
        )
        self.assertEqual(verified.returncode, 0, verified.stderr)

    def test_a_key_openssl_cannot_use_is_refused(self) -> None:
        self.key.write_text('not a key\n', encoding='utf-8')
        with self.assertRaisesRegex(click.ClickException, 'openssl'):
            self.jwt()


class TestTheRequest(_KeyCase):
    def test_it_returns_the_token(self) -> None:
        self.assertEqual(self.mint(), _TOKEN)

    def test_it_asks_the_installation_with_the_jwt(self) -> None:
        self.mint()
        path, _body, headers = self.sent[0]
        self.assertEqual(
            (path, headers['Authorization'].split()[0],
             headers['Accept'], headers['X-GitHub-Api-Version']),
            ('/app/installations/42/access_tokens', 'Bearer',
             'application/vnd.github+json', '2022-11-28'),
        )

    def test_the_token_is_held_to_what_a_run_does(self) -> None:
        self.mint()
        self.assertEqual(
            json.loads(self.sent[0][1]), {'permissions': PERMISSIONS}
        )

    def test_a_read_only_token_asks_for_the_read_permissions(self) -> None:
        self.mint(permissions=READ_PERMISSIONS)
        self.assertEqual(self.permissions_sent(), READ_PERMISSIONS)

    def test_it_is_held_to_the_repositories_named(self) -> None:
        self.mint(('app', 'docs'))
        self.assertEqual(
            json.loads(self.sent[0][1])['repositories'], ['app', 'docs']
        )

    def test_a_refusal_names_githubs_message_not_the_jwt(self) -> None:
        self.answer = (401, b'{"message": "A JSON web token could not be'
                            b' decoded"}')
        with self.assertRaises(click.ClickException) as caught:
            self.mint()
        message = caught.exception.format_message()
        jwt = self.sent[0][2]['Authorization'].split()[1]
        self.assertEqual(
            ('HTTP 401' in message, 'could not be decoded' in message,
             jwt in message),
            (True, True, False),
        )

    def test_an_answer_without_a_token_is_refused(self) -> None:
        self.answer = (201, b'{"expires_at": "x"}')
        with self.assertRaisesRegex(click.ClickException, 'without a token'):
            self.mint()


class TestTheReadPermissions(unittest.TestCase):
    def test_they_only_read(self) -> None:
        self.assertEqual(set(READ_PERMISSIONS.values()), {'read'})

    def test_they_cover_what_a_run_may_write(self) -> None:
        self.assertLessEqual(PERMISSIONS.keys(), READ_PERMISSIONS.keys())

    def test_they_also_read_ci_and_alerts(self) -> None:
        self.assertLessEqual(
            {'actions', 'checks', 'statuses', 'security_events',
             'vulnerability_alerts'},
            READ_PERMISSIONS.keys(),
        )

    def test_they_never_read_secrets_or_settings(self) -> None:
        self.assertFalse(
            {'secret_scanning_alerts', 'secrets', 'administration',
             'environments'} & READ_PERMISSIONS.keys()
        )


class TestTheKeyFile(_KeyCase):
    def test_an_owner_only_key_is_taken(self) -> None:
        self.assertEqual(key_file(str(self.key)), self.key)

    def test_a_key_others_may_read_is_refused(self) -> None:
        for mode in (0o640, 0o604, 0o660, 0o606):
            with self.subTest(mode=oct(mode)):
                os.chmod(self.key, mode)
                with self.assertRaisesRegex(click.ClickException, '0600'):
                    key_file(str(self.key))

    def test_a_link_is_refused(self) -> None:
        link = self.dir / 'link.pem'
        os.symlink(self.key, link)
        with self.assertRaisesRegex(click.ClickException, 'not a link'):
            key_file(str(link))

    def test_a_folder_is_refused(self) -> None:
        with self.assertRaisesRegex(click.ClickException, 'regular file'):
            key_file(str(self.dir))

    def test_a_missing_key_is_refused(self) -> None:
        with self.assertRaisesRegex(click.ClickException, 'cannot read'):
            key_file(str(self.dir / 'nowhere.pem'))


class TestTheRepositories(unittest.TestCase):
    def test_their_names_are_sent(self) -> None:
        self.assertEqual(repo_names(['o/app', 'o/docs']), ['app', 'docs'])

    def test_a_value_that_is_not_owner_and_name_is_refused(self) -> None:
        for value in ('app', '/app', 'o/', 'o/a/b'):
            with (
                self.subTest(value=value),
                self.assertRaises(click.BadParameter),
            ):
                repo_names([value])

    def test_two_owners_are_refused(self) -> None:
        with self.assertRaises(click.BadParameter):
            repo_names(['o/app', 'p/app'])


class TestTheOpener(unittest.TestCase):
    def test_it_opens_nothing_but_https(self) -> None:
        for url in ('file:///etc/hostname', 'http://127.0.0.1:9/x',
                    'data:,hello'):
            with (
                self.subTest(url=url),
                self.assertRaises(urllib.error.URLError),
            ):
                github_app_token._https_only().open(url, timeout=1)


class TestTheCommand(_KeyCase):
    def invoke(self, *args: str) -> Result:
        with mock.patch.object(github_app_token, 'https_post', self.post):
            return CliRunner().invoke(github_app_token.main, [
                '--app-id', '7', '--installation-id', '42',
                '--key', str(self.key), *args,
            ])

    def test_stdout_carries_only_the_token(self) -> None:
        result = self.invoke('--repo', 'o/app')
        self.assertEqual(
            (result.exit_code, result.stdout), (0, f'{_TOKEN}\n')
        )

    def test_it_asks_to_write_by_default(self) -> None:
        self.invoke()
        self.assertEqual(self.permissions_sent(), PERMISSIONS)

    def test_read_only_asks_only_to_read(self) -> None:
        self.invoke('--read-only')
        self.assertEqual(self.permissions_sent(), READ_PERMISSIONS)

    def test_ids_must_be_positive(self) -> None:
        for flag in ('--app-id', '--installation-id'):
            with self.subTest(flag=flag):
                result = CliRunner().invoke(github_app_token.main, [
                    '--app-id', '7', '--installation-id', '42',
                    '--key', str(self.key), flag, '0',
                ])
                self.assertEqual(result.exit_code, 2, result.output)

    def test_a_refusal_prints_no_token(self) -> None:
        self.answer = (403, b'{"message": "Forbidden"}')
        result = self.invoke()
        self.assertEqual(
            (result.exit_code, _TOKEN in result.output), (1, False)
        )


if __name__ == '__main__':
    unittest.main()
