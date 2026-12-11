"""A runner reading its agent VMs through the sbx service."""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from unittest import mock

import click

from sbx_omnigent.sbx_access.agent_vms import AgentVms
from sbx_omnigent.sbx_access.calls import Sbx
from sbx_omnigent.sbx_access.client import ServiceAccess
from sbx_omnigent.sbx_access.config import Caller
from sbx_omnigent.sbx_access.protocol import AnyRequest, ReadVm, Reply
from sbx_omnigent.sbx_access.vm_read_client import READ_BUDGET_S, ServiceReads
from tests.support.sbx_service import serve_in_thread
from tests.support.sbx_vms import FakeVms


class _Service:
    """Answers each request with the next reply, recording it."""

    def __init__(self, *replies: Reply | click.ClickException) -> None:
        self.replies = list(replies)
        self.asked: list[tuple[AnyRequest, float]] = []

    def __call__(
        self, request: AnyRequest, timeout_s: float
    ) -> tuple[Reply, int]:
        self.asked.append((request, timeout_s))
        reply = self.replies.pop(0)
        if isinstance(reply, click.ClickException):
            raise reply
        return reply, 0


class _ReadsTest(unittest.TestCase):
    def reads(self, *replies: Reply | click.ClickException) -> ServiceReads:
        self.service = _Service(*replies)
        self.said: list[str] = []
        return ServiceReads(self.service, say=self.said.append)


class TestWhatItAsks(_ReadsTest):
    def test_one_read_of_the_named_vm_within_its_budget(self) -> None:
        self.reads(Reply(ok=True, text='x')).pane('managed-ab12')
        ((request, budget),) = self.service.asked
        self.assertEqual(
            request,
            ReadVm(call='read-vm', sandbox='managed-ab12', what='pane'),
        )
        self.assertEqual(budget, READ_BUDGET_S)

    def test_each_read_names_its_own_script(self) -> None:
        reads = self.reads(*[Reply(ok=True)] * 3)
        reads.pane('managed-ab12')
        reads.versions('managed-ab12')
        reads.auth_failure('managed-ab12')
        self.assertEqual(
            [r.what for r, _ in self.service.asked],
            ['pane', 'versions', 'auth-failure'],
        )

    def test_a_name_the_service_would_refuse_is_not_sent(self) -> None:
        reads = self.reads()
        self.assertIsNone(reads.pane('--help'))
        self.assertEqual(self.service.asked, [])
        self.assertIn("'--help' is not a name", self.said[0])


class TestWhatItReturns(_ReadsTest):
    def test_the_pane(self) -> None:
        reads = self.reads(Reply(ok=True, text='> 1. Yes'))
        self.assertEqual(reads.pane('managed-ab12'), '> 1. Yes')

    def test_no_pane(self) -> None:
        self.assertIsNone(self.reads(Reply(ok=True)).pane('managed-ab12'))

    def test_the_versions_of_the_clis_it_knows(self) -> None:
        reads = self.reads(Reply(
            ok=True, versions={'claude': '2.1.325', 'rm -rf': '1.0.0'},
        ))
        self.assertEqual(reads.versions('managed-ab12'), {'claude': '2.1.325'})

    def test_no_versions(self) -> None:
        self.assertEqual(self.reads(Reply(ok=True)).versions('m-1'), {})

    def test_a_known_authentication_phrase(self) -> None:
        reads = self.reads(Reply(ok=True, text='could not be refreshed'))
        self.assertEqual(
            reads.auth_failure('managed-ab12'), 'could not be refreshed'
        )

    def test_any_other_text_is_never_taken_as_the_phrase(self) -> None:
        reads = self.reads(Reply(ok=True, text='token=sk-secret 401'))
        self.assertIsNone(reads.auth_failure('managed-ab12'))


class TestWhenItCannotRead(_ReadsTest):
    def test_a_refusal_reads_as_nothing_and_is_said(self) -> None:
        reads = self.reads(Reply(ok=False, error='not a VM of alpha'))
        self.assertIsNone(reads.pane('managed-ab12'))
        (said,) = self.said
        self.assertIn('the sbx service: not a VM of alpha', said)

    def test_each_reason_is_said_once(self) -> None:
        refused = Reply(ok=False, error='not a VM of alpha')
        reads = self.reads(refused, refused, Reply(ok=False, error='hung'))
        reads.pane('managed-ab12')
        reads.versions('managed-ab12')
        reads.auth_failure('managed-ab12')
        self.assertEqual(len(self.said), 2)
        self.assertIn('hung', self.said[1])

    def test_a_service_it_cannot_reach(self) -> None:
        reads = self.reads(click.ClickException('no such socket'))
        self.assertEqual(reads.versions('managed-ab12'), {})
        self.assertIn('no such socket', self.said[0])


#: This test process, as the runner the service answers.
_ME = Caller('run-test', os.geteuid(), 'alpha', '/srv/runs/alpha')


class _Panes:
    """Reads that show each VM's pane, recording which were read."""

    def __init__(self) -> None:
        self.read: list[str] = []

    def pane(self, sandbox: str) -> str | None:
        self.read.append(sandbox)
        return f'pane of {sandbox}'

    def versions(self, sandbox: str) -> dict[str, str]:
        self.read.append(sandbox)
        return {}

    def auth_failure(self, sandbox: str) -> str | None:
        self.read.append(sandbox)
        return None


class TestThroughTheService(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.mkdtemp(prefix='sbx-vm-reads-')
        self.addCleanup(shutil.rmtree, folder, True)
        path = os.path.join(folder, 'sbx.sock')
        mounts = {
            'managed-ab12': ('/srv/runs/alpha/r1/nodes/impl',),
            'managed-cd34': ('/srv/runs/beta/r1/nodes/impl',),
        }
        self.panes = _Panes()
        serve_in_thread(
            self, path, {_ME.uid: _ME},
            sbx=Sbx(
                vms=FakeVms().vms(None),
                agent_vms=AgentVms(workspaces=mounts.get, reads=self.panes),
            ),
            say=lambda _line: None,
        )
        echo = mock.patch.object(click, 'echo')
        self.echo = echo.start()
        self.addCleanup(echo.stop)
        self.reads = ServiceAccess(path).vm_reads()

    def test_its_own_vm_is_read(self) -> None:
        self.assertEqual(
            self.reads.pane('managed-ab12'), 'pane of managed-ab12'
        )

    def test_another_projects_vm_is_not(self) -> None:
        self.assertIsNone(self.reads.pane('managed-cd34'))
        self.assertEqual(self.panes.read, [])
        self.assertIn("is not a VM of 'alpha'", self.echo.call_args[0][0])

    def test_one_access_says_a_reason_once(self) -> None:
        self.reads.pane('managed-cd34')
        self.reads.versions('managed-cd34')
        self.assertEqual(self.echo.call_count, 1)


if __name__ == '__main__':
    unittest.main()
