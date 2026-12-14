"""The service user's Codex login, read by a runner of its own user."""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from datetime import UTC, datetime
from unittest import mock

import click

from sbx_omnigent import codex
from sbx_omnigent.sbx_access.calls import Sbx, answer
from sbx_omnigent.sbx_access.client import ServiceAccess
from sbx_omnigent.sbx_access.config import Caller
from sbx_omnigent.sbx_access.host_client import (
    ASK_BUDGET_S,
    CODEX_LOGIN_BUDGET_S,
    CODEX_UNCHECKED,
    HostUnknown,
    ServiceHost,
)
from sbx_omnigent.sbx_access.host_facts import LocalHost
from sbx_omnigent.sbx_access.host_protocol import (
    AskHost,
    CodexLogin,
    CodexState,
)
from sbx_omnigent.sbx_access.protocol import (
    AnyRequest,
    ProtocolError,
    Reply,
    read_reply,
    read_request,
    write_reply,
)
from sbx_omnigent.vm_budget.listing import Listing
from tests.support.sbx_service import serve_in_thread
from tests.support.sbx_vms import FakeVms

_EXPIRY = datetime(2026, 12, 24, 6, 30, tzinfo=UTC)

#: What a credential the service cannot read is refused with: it names
#: a path under the service user's home, which never leaves it.
_UNREADABLE = codex.CodexAuthError(
    'no Codex credential at /home/server-user/.codex/auth.json'
)


class _Host:
    """The service user's Codex login, faked."""

    def __init__(self) -> None:
        self.expiry: datetime | Exception | None = _EXPIRY
        self.login: str | Exception | None = None

    def codex_expiry(self) -> datetime | None:
        if isinstance(self.expiry, Exception):
            raise self.expiry
        return self.expiry

    def codex_login(self) -> str | None:
        if isinstance(self.login, Exception):
            raise self.login
        return self.login


class TestTheWire(unittest.TestCase):
    def test_each_codex_question_is_a_request(self) -> None:
        for what in ('codex', 'codex-login'):
            with self.subTest(what=what):
                self.assertEqual(
                    read_request(
                        f'{{"call": "host", "what": "{what}"}}'.encode()
                    ),
                    AskHost(call='host', what=what),
                )

    def test_a_question_carrying_a_path_is_refused(self) -> None:
        with self.assertRaises(ProtocolError):
            read_request(b'{"call": "host", "what": "codex", "path": "/"}')

    def test_the_answers_come_back_as_sent(self) -> None:
        for reply in (
            Reply(ok=True, codex=CodexState(found=True, expires_at=1.5e9)),
            Reply(ok=True, codex=CodexState(found=True)),
            Reply(ok=True, codex=CodexState(found=False)),
            Reply(ok=True, codex_login=CodexLogin(status='rejected')),
        ):
            with self.subTest(reply=reply):
                self.assertEqual(read_reply(write_reply(reply)[:-1]), reply)

    def test_an_unknown_login_status_is_refused(self) -> None:
        with self.assertRaises(ProtocolError):
            read_reply(b'{"ok": true, "codex_login": {"status": "maybe"}}')


class TestTheServiceAnswers(unittest.TestCase):
    def setUp(self) -> None:
        self.host = _Host()
        self.sbx = Sbx(vms=FakeVms().vms(None), host=self.host)

    def ask(self, what: str) -> Reply:
        caller = Caller('run-alpha', 1001, 'alpha', '/srv/runs/alpha')
        return answer(
            AskHost.model_validate({'call': 'host', 'what': what}),
            caller, self.sbx,
        )

    def test_when_its_token_expires(self) -> None:
        self.assertEqual(
            self.ask('codex').codex,
            CodexState(found=True, expires_at=_EXPIRY.timestamp()),
        )

    def test_a_token_whose_expiry_it_cannot_read(self) -> None:
        self.host.expiry = None
        self.assertEqual(self.ask('codex').codex, CodexState(found=True))

    def test_no_credential_is_said_without_why(self) -> None:
        self.host.expiry = _UNREADABLE
        reply = self.ask('codex')
        self.assertEqual(reply.codex, CodexState(found=False))
        self.assertNotIn(b'/home/', write_reply(reply))

    def test_each_login_outcome(self) -> None:
        cases = (
            (None, 'ok'),
            ('codex: doctor unreadable', 'unknown'),
            (codex.CodexLoginRejected('nope'), 'rejected'),
        )
        for login, status in cases:
            with self.subTest(status=status):
                self.host.login = login
                self.assertEqual(
                    self.ask('codex-login').codex_login,
                    CodexLogin(status=status),
                )


class _Service:
    """Answers with one reply, recording the request and its budget."""

    def __init__(self, reply: Reply | click.ClickException) -> None:
        self.reply = reply
        self.asked: list[tuple[AnyRequest, float]] = []

    def __call__(
        self, request: AnyRequest, timeout_s: float
    ) -> tuple[Reply, int]:
        self.asked.append((request, timeout_s))
        if isinstance(self.reply, click.ClickException):
            raise self.reply
        return self.reply, 0


def _no_listing() -> Listing:
    raise AssertionError('a Codex question lists nothing')


class TestTheRunnersSide(unittest.TestCase):
    def host(self, reply: Reply | click.ClickException) -> ServiceHost:
        self.service = _Service(reply)
        return ServiceHost(self.service, _no_listing)

    def test_the_expiry_the_service_read(self) -> None:
        state = CodexState(found=True, expires_at=_EXPIRY.timestamp())
        host = self.host(Reply(ok=True, codex=state))
        self.assertEqual(host.codex_expiry(), _EXPIRY)
        self.assertEqual(
            self.service.asked,
            [(AskHost(call='host', what='codex'), ASK_BUDGET_S)],
        )

    def test_an_expiry_it_could_not_read(self) -> None:
        reply = Reply(ok=True, codex=CodexState(found=True))
        self.assertIsNone(self.host(reply).codex_expiry())

    def test_no_credential_is_a_codex_refusal(self) -> None:
        reply = Reply(ok=True, codex=CodexState(found=False))
        with self.assertRaises(codex.CodexAuthError) as caught:
            self.host(reply).codex_expiry()
        self.assertIn("sbx service's user", str(caught.exception))

    def test_an_expiry_it_cannot_learn_is_never_guessed(self) -> None:
        refused = Reply(ok=False, error='uid 1001 is not a user')
        for reply in (refused, Reply(ok=True),
                      click.ClickException('no socket')):
            with self.subTest(reply=reply), self.assertRaises(HostUnknown):
                self.host(reply).codex_expiry()

    def test_the_login_check_has_codex_doctors_budget(self) -> None:
        reply = Reply(ok=True, codex_login=CodexLogin(status='ok'))
        self.assertIsNone(self.host(reply).codex_login())
        self.assertEqual(
            self.service.asked,
            [(AskHost(call='host', what='codex-login'), CODEX_LOGIN_BUDGET_S)],
        )
        self.assertGreater(CODEX_LOGIN_BUDGET_S, codex.DOCTOR_TIMEOUT_S)

    def test_a_rejected_login_names_the_service_user(self) -> None:
        reply = Reply(ok=True, codex_login=CodexLogin(status='rejected'))
        with self.assertRaises(codex.CodexLoginRejected) as caught:
            self.host(reply).codex_login()
        said = str(caught.exception)
        self.assertIn("Re-authenticate as the sbx service's user", said)
        self.assertIn(codex.SKIP_LOGIN_CHECK_FLAG, said)

    def test_a_login_it_could_not_check_warns(self) -> None:
        reply = Reply(ok=True, codex_login=CodexLogin(status='unknown'))
        self.assertEqual(self.host(reply).codex_login(), CODEX_UNCHECKED)

    def test_a_login_it_cannot_learn_is_never_guessed(self) -> None:
        with self.assertRaises(HostUnknown):
            self.host(Reply(ok=True)).codex_login()


class TestLocalHost(unittest.TestCase):
    def test_this_users_credential_is_read(self) -> None:
        auth = {'tokens': {'access_token': 'x'}}
        with mock.patch.object(
            codex, 'read_host_auth', return_value=auth
        ), mock.patch.object(
            codex, 'access_token_expiry', return_value=_EXPIRY
        ) as expiry:
            self.assertEqual(LocalHost().codex_expiry(), _EXPIRY)
        expiry.assert_called_once_with(auth)

    def test_this_users_login_is_probed(self) -> None:
        with mock.patch.object(
            codex, 'probe_login', return_value='warned'
        ):
            self.assertEqual(LocalHost().codex_login(), 'warned')


class TestThroughTheService(unittest.TestCase):
    def test_the_service_users_expiry_reaches_the_runner(self) -> None:
        folder = tempfile.mkdtemp(prefix='sbx-codex-')
        self.addCleanup(shutil.rmtree, folder, True)
        path = os.path.join(folder, 'sbx.sock')
        me = Caller('run-test', os.geteuid(), 'alpha', '/srv/runs/alpha')
        serve_in_thread(
            self, path, {me.uid: me},
            sbx=Sbx(vms=FakeVms().vms(None), host=_Host()),
            say=lambda _line: None,
        )
        host = ServiceAccess(path).host()
        self.assertEqual(host.codex_expiry(), _EXPIRY)
        self.assertIsNone(host.codex_login())


if __name__ == '__main__':
    unittest.main()
