"""The sbx service reading a caller's agent VMs, and no one else's."""

from __future__ import annotations

import unittest

from sbx_omnigent.sbx_access.agent_vms import (
    MAX_TEXT,
    AgentVms,
    mounts_under,
    read_vm,
)
from sbx_omnigent.sbx_access.calls import Sbx, answer
from sbx_omnigent.sbx_access.config import Caller
from sbx_omnigent.sbx_access.protocol import ReadVm
from sbx_omnigent.sbx_access.workspaces import WorkspacesError
from tests.support.sbx_vms import FakeVms

_ALPHA = Caller('run-alpha', 1001, 'alpha', '/srv/runs/alpha')

#: How the server mounts a writer's worktree, and a reviewer's.
_WRITER = ('/srv/runs/alpha/r1/nodes/impl',)
_REVIEWER = ('/tmp/sbx-managed-ab12-x', '/srv/runs/alpha/r1/nodes/impl:ro')


class _Reads:
    """Fake reads, recording which VM each was made of."""

    def __init__(self) -> None:
        self.made: list[tuple[str, str]] = []
        self.text: str | None = 'the pane'
        self.phrase: str | None = '401 unauthorized'

    def pane(self, sandbox: str) -> str | None:
        self.made.append(('pane', sandbox))
        return self.text

    def versions(self, sandbox: str) -> dict[str, str]:
        self.made.append(('versions', sandbox))
        return {'claude': '2.1.325'}

    def auth_failure(self, sandbox: str) -> str | None:
        self.made.append(('auth-failure', sandbox))
        return self.phrase


class _ReadTest(unittest.TestCase):
    def setUp(self) -> None:
        self.reads = _Reads()
        self.mounts: dict[str, tuple[str, ...]] = {'managed-ab12': _WRITER}
        self.listing_error: WorkspacesError | None = None

    def workspaces(self, sandbox: str) -> tuple[str, ...] | None:
        if self.listing_error is not None:
            raise self.listing_error
        return self.mounts.get(sandbox)

    def read(self, what: str = 'pane', sandbox: str = 'managed-ab12'):
        request = ReadVm.model_validate(
            {'call': 'read-vm', 'sandbox': sandbox, 'what': what}
        )
        return read_vm(
            request, _ALPHA,
            AgentVms(workspaces=self.workspaces, reads=self.reads),
        )


class TestReadingTheCallersVm(_ReadTest):
    def test_its_pane(self) -> None:
        reply = self.read('pane')
        self.assertEqual((reply.ok, reply.text), (True, 'the pane'))
        self.assertEqual(self.reads.made, [('pane', 'managed-ab12')])

    def test_its_versions(self) -> None:
        reply = self.read('versions')
        self.assertEqual(reply.versions, {'claude': '2.1.325'})
        self.assertIsNone(reply.text)

    def test_the_failure_its_log_shows(self) -> None:
        reply = self.read('auth-failure')
        self.assertEqual(reply.text, '401 unauthorized')
        self.assertEqual(self.reads.made, [('auth-failure', 'managed-ab12')])

    def test_nothing_found_is_no_text(self) -> None:
        self.reads.text = None
        reply = self.read('pane')
        self.assertEqual((reply.ok, reply.text), (True, None))

    def test_a_reviewers_vm_is_its_too(self) -> None:
        self.mounts['managed-ab12'] = _REVIEWER
        self.assertTrue(self.read().ok)

    def test_a_long_pane_keeps_its_end(self) -> None:
        self.reads.text = 'a' * 10 + 'b' * MAX_TEXT
        self.assertEqual(self.read().text, 'b' * MAX_TEXT)


class TestReadingAnotherVm(_ReadTest):
    def assert_refused(self, words: str, sandbox: str = 'managed-ab12'):
        reply = self.read(sandbox=sandbox)
        self.assertFalse(reply.ok)
        self.assertIn(words, reply.error or '')
        self.assertEqual(self.reads.made, [])

    def test_another_projects_vm(self) -> None:
        self.mounts['managed-ab12'] = ('/srv/runs/beta/r1/nodes/impl',)
        self.assert_refused("is not a VM of 'alpha'")

    def test_a_vm_of_the_servers_own(self) -> None:
        self.mounts['managed-ab12'] = ('/tmp/agy-auth-trusted-ws',)
        self.assert_refused('mounts nothing under /srv/runs/alpha')

    def test_a_vm_that_mounts_nothing(self) -> None:
        self.mounts['managed-ab12'] = ()
        self.assert_refused("is not a VM of 'alpha'")

    def test_a_vm_sbx_does_not_list(self) -> None:
        self.assert_refused("sbx lists no 'managed-zz'", 'managed-zz')

    def test_a_listing_sbx_cannot_give(self) -> None:
        self.listing_error = WorkspacesError('cannot list sandboxes: hung')
        self.assert_refused('cannot list sandboxes: hung')


class TestWhatLiesUnderARunRoot(unittest.TestCase):
    root = '/srv/runs/alpha'

    def test_a_folder_below_it(self) -> None:
        self.assertTrue(mounts_under(['/srv/runs/alpha/r1/n'], self.root))

    def test_a_read_only_folder_below_it(self) -> None:
        self.assertTrue(mounts_under(['/srv/runs/alpha/r1:ro'], self.root))

    def test_the_root_itself(self) -> None:
        self.assertTrue(mounts_under([self.root], self.root))

    def test_the_root_itself_read_only(self) -> None:
        self.assertTrue(mounts_under([self.root + ':ro'], self.root))

    def test_one_of_several(self) -> None:
        self.assertTrue(
            mounts_under(['/tmp/x', '/srv/runs/alpha/r'], self.root)
        )

    def test_a_sibling_whose_name_starts_the_same(self) -> None:
        self.assertFalse(mounts_under(['/srv/runs/alphabet/r'], self.root))

    def test_a_folder_that_climbs_out(self) -> None:
        self.assertFalse(
            mounts_under(['/srv/runs/alpha/../beta/r'], self.root)
        )

    def test_folders_not_written_plainly(self) -> None:
        for path in (
            '/srv/runs/alpha//r', '/srv/runs/alpha/./r', '/srv/runs/alpha/',
            'srv/runs/alpha/r', '', ':ro',
        ):
            with self.subTest(path=path):
                self.assertFalse(mounts_under([path], self.root))

    def test_another_mode_suffix_is_part_of_the_name(self) -> None:
        self.assertTrue(mounts_under(['/srv/runs/alpha/r:rw'], self.root))
        self.assertFalse(mounts_under(['/srv/runs/alpha:rw'], self.root))


class TestTheServiceAnswersIt(unittest.TestCase):
    def test_a_read_request_reaches_the_guard(self) -> None:
        reads = _Reads()
        sbx = Sbx(
            vms=FakeVms().vms(None),
            agent_vms=AgentVms(
                workspaces=lambda _name: _WRITER, reads=reads,
            ),
        )
        request = ReadVm(call='read-vm', sandbox='managed-ab12', what='pane')
        reply = answer(request, _ALPHA, sbx)
        self.assertEqual(reply.text, 'the pane')


if __name__ == '__main__':
    unittest.main()
