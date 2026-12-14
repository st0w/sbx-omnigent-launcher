"""A runner of its own user checks the service user's Codex login."""

from __future__ import annotations

import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path

import click

from sbx_omnigent import codex
from sbx_omnigent.pipeline.load import load_pipeline
from sbx_omnigent.pipeline.model import PipelineConfig
from sbx_omnigent.runner.preflight.served_codex import require_served_codex

_PIPELINE = """\
name: app
repo: /nonexistent/repo
agents:
  build: {{template: coder, model: claude-sonnet-5}}
{extra}stages:
  - {{id: build, run: build, write: true}}
"""

_CODEX = (
    '  check: {template: bug-reviewer, harness: codex-native, '
    'model: gpt-5}\n'
)

_NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)


def _config(extra: str = _CODEX) -> PipelineConfig:
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / 'pipeline.yaml'
        path.write_text(_PIPELINE.format(extra=extra), encoding='utf-8')
        return load_pipeline(path)


class _Host:
    """The service's answers, faked; records what was asked."""

    def __init__(self) -> None:
        self.expiry: datetime | None = _NOW + timedelta(days=9)
        self.expiry_error: Exception | None = None
        self.login: str | None = None
        self.login_error: Exception | None = None
        self.asked: list[str] = []

    def codex_expiry(self) -> datetime | None:
        self.asked.append('expiry')
        if self.expiry_error is not None:
            raise self.expiry_error
        return self.expiry

    def codex_login(self) -> str | None:
        self.asked.append('login')
        if self.login_error is not None:
            raise self.login_error
        return self.login


class TestTheServiceUsersCodexLogin(unittest.TestCase):
    def setUp(self) -> None:
        self.host = _Host()
        self.said: list[str] = []

    def require(self, extra: str = _CODEX, *, skip: bool = False) -> None:
        require_served_codex(
            _config(extra), self.host, skip_login=skip, now=_NOW,
            echo=self.said.append,
        )

    def refusal(self) -> str:
        with self.assertRaises(click.ClickException) as caught:
            self.require()
        return caught.exception.format_message()

    def test_a_pipeline_without_codex_asks_nothing(self) -> None:
        self.require('')
        self.assertEqual(self.host.asked, [])

    def test_a_usable_login_passes_silently(self) -> None:
        self.require()
        self.assertEqual(
            (self.host.asked, self.said), (['expiry', 'login'], [])
        )

    def test_no_credential_names_the_agents_and_the_service_user(self):
        self.host.expiry_error = codex.CodexAuthError('none there')
        said = self.refusal()
        self.assertIn('agent(s) (check)', said)
        self.assertIn(
            f"Re-authenticate as the sbx service's user with:\n"
            f'  {codex.RELOGIN_HINT}',
            said,
        )

    def test_an_expired_token_refuses_before_the_login_is_asked(self):
        self.host.expiry = _NOW - timedelta(minutes=1)
        self.assertIn('expired', self.refusal())
        self.assertEqual(self.host.asked, ['expiry'])

    def test_a_token_expiring_soon_warns(self) -> None:
        self.host.expiry = _NOW + timedelta(hours=2)
        self.require()
        said = self.said[0]
        self.assertIn("Re-authenticate as the sbx service's user", said)

    def test_an_unreadable_expiry_warns(self) -> None:
        self.host.expiry = None
        self.require()
        self.assertIn('could not read an expiry', self.said[0])

    def test_a_rejected_login_refuses(self) -> None:
        self.host.login_error = codex.CodexLoginRejected('handshake failed')
        self.assertIn('handshake failed', self.refusal())

    def test_a_login_that_could_not_be_checked_warns(self) -> None:
        self.host.login = 'codex: not checked'
        self.require()
        self.assertEqual(self.said, ['[preflight] codex: not checked'])

    def test_skipping_never_asks_about_the_login(self) -> None:
        self.host.login_error = codex.CodexLoginRejected('handshake failed')
        self.require(skip=True)
        self.assertEqual(self.host.asked, ['expiry'])
        self.assertIn('not checked', self.said[0])

    def test_skipping_still_refuses_an_expired_token(self) -> None:
        self.host.expiry = _NOW - timedelta(minutes=1)
        with self.assertRaises(click.ClickException):
            self.require(skip=True)

    def test_a_service_that_cannot_say_refuses(self) -> None:
        self.host.expiry_error = click.ClickException('the sbx service: down')
        self.assertIn('down', self.refusal())


if __name__ == '__main__':
    unittest.main()
