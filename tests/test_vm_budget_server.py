"""The server publishes the VM budget, and admits each session's VM."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

import click

from sbx_omnigent import launcher as launcher_mod
from sbx_omnigent.entrypoint import _build_sbx_config
from sbx_omnigent.launcher import SbxLauncher
from sbx_omnigent.vm_budget import (
    folders,
    leases,
    lock,
    record,
    server,
    session,
)
from sbx_omnigent.vm_budget.ledger import Ledger
from sbx_omnigent.vm_budget.owner import Owner
from sbx_omnigent.vm_budget.record import Budget
from sbx_omnigent.vm_budget.sizes import GIB
from tests.support.vm_host import mine, pretend_host_memory

_SERVER_URL = 'http://host.docker.internal:6767'


class _Root(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix='vm-server-')
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = os.path.join(self.tmp, 'wt')
        pretend_host_memory(self, 64)


class TestStart(_Root):
    def test_no_worktree_root_means_no_budget(self) -> None:
        self.assertIsNone(server.start(None, '8g', '6g'))

    def test_the_budget_is_published_for_runners(self) -> None:
        self.assertIsInstance(server.start(self.root, '10g', '6g'), Ledger)
        self.assertEqual(
            record.read(self.root), Budget(budget=54 * GIB, session_vm=6 * GIB)
        )

    def test_it_makes_its_own_subfolder_and_the_lock_file(self) -> None:
        # Runners of other users open the lock file; they cannot make
        # it.
        server.start(self.root, '10g', '6g')
        top = os.path.join(self.root, record.FOLDER)
        self.assertTrue(os.path.isfile(os.path.join(top, lock.LOCK)))
        self.assertTrue(os.path.isdir(os.path.join(top, str(os.geteuid()))))

    def test_records_of_the_old_layout_are_removed(self) -> None:
        # A restart ended every VM they could name.
        top = os.path.join(self.root, record.FOLDER)
        os.makedirs(top, 0o750)
        stale = os.path.join(top, 'vm-box.json')
        with open(stale, 'w', encoding='utf-8') as fh:
            fh.write('{}')
        server.start(self.root, '10g', '6g')
        self.assertFalse(os.path.exists(stale))

    def test_a_reserve_that_is_not_a_string_is_refused(self) -> None:
        for bad in (8, ['8g'], True):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError) as caught:
                    server.start(self.root, bad, '6g')
                self.assertIn('vm_memory_reserve', str(caught.exception))

    def test_a_budget_that_holds_no_vm_stops_the_server(self) -> None:
        with self.assertRaises(ValueError) as caught:
            server.start(self.root, '60g', '6g')
        self.assertIn('cannot publish the VM budget', str(caught.exception))

    def test_a_root_it_cannot_write_stops_the_server(self) -> None:
        blocker = os.path.join(self.tmp, 'a-file')
        with open(blocker, 'w') as fh:
            fh.write('x')
        with self.assertRaises(ValueError):
            server.start(os.path.join(blocker, 'wt'), None, '6g')

    def test_the_server_config_reaches_its_launchers(self) -> None:
        config = _build_sbx_config({
            'server_url': _SERVER_URL,
            'sbx': {'worktree_root': self.root, 'memory': '6g',
                    'vm_memory_reserve': '4g'},
        })
        launcher = config.launcher_factory()
        self.assertIsInstance(launcher._vm_budget, Ledger)
        self.assertEqual(record.read(self.root).budget, 60 * GIB)


class _Ledgered(_Root):
    """A budget of two session VMs, and a ledger over it."""

    def setUp(self) -> None:
        super().setUp()
        record.publish(self.root, Budget(budget=8 * GIB, session_vm=4 * GIB))
        self.folder = folders.own(
            os.path.join(self.root, record.FOLDER), os.geteuid()
        )
        self.listed: set[str] = set()
        self.ledger = Ledger(
            self.root,
            listed=lambda: mine(*self.listed),
            sleep=lambda _s: None,
        )

    def fill(self) -> None:
        for name in ('a', 'b'):
            leases.write(self.folder, leases.vm_file(name), leases.Lease(
                memory=4 * GIB, owner=Owner(pid=1, start=0), sandbox=name,
                created=True,
            ))
            self.listed.add(name)


class TestSessionAdmission(_Ledgered):
    def test_no_ledger_admits_anything(self) -> None:
        with session.session_admission(None, 'box', None):
            pass

    def test_no_room_is_the_launchers_own_failure(self) -> None:
        self.fill()
        with mock.patch.object(session, 'SESSION_WAIT_S', 0):
            with self.assertRaises(click.ClickException) as caught:
                with session.session_admission(self.ledger, 'box', None):
                    self.fail('admitted')
        self.assertIn('no room for sandbox box', str(caught.exception))

    def test_a_failure_while_creating_passes_through_unchanged(self) -> None:
        with self.assertRaises(RuntimeError):
            with session.session_admission(self.ledger, 'box', None):
                raise RuntimeError('boom')
        self.assertEqual(leases.read_all(self.folder), {})

    def test_a_vm_is_charged_a_session_vms_memory(self) -> None:
        with session.session_admission(self.ledger, 'box', '/wt/x'):
            pass
        lease = leases.read_all(self.folder)['vm-box.json']
        self.assertEqual(lease.memory, 4 * GIB)
        self.assertEqual(lease.worktree, '/wt/x')
        self.assertTrue(lease.created)


class TestTheLauncherCreatesOnlyWhatFits(_Ledgered):
    def _create(self) -> mock.Mock:
        launcher = SbxLauncher(
            image='img:1', vm_budget=self.ledger, provision_stagger_s=0
        )
        done = subprocess.CompletedProcess([], 0, '', '')
        with mock.patch.object(
            launcher, '_run_local', return_value=done
        ) as run:
            launcher._create_sandbox('box', ['/w'], worktree='/wt/x')
        return run

    def test_a_vm_that_fits_is_created_and_leased(self) -> None:
        self._create().assert_called_once()
        self.assertTrue(
            leases.read_all(self.folder)['vm-box.json'].created
        )

    def test_a_vm_that_does_not_fit_is_never_created(self) -> None:
        self.fill()
        with (
            mock.patch.object(session, 'SESSION_WAIT_S', 0),
            mock.patch.object(launcher_mod.SbxLauncher, '_run_local') as run,
        ):
            launcher = SbxLauncher(image='img:1', vm_budget=self.ledger)
            with self.assertRaises(click.ClickException):
                launcher._create_sandbox('box', ['/w'])
        run.assert_not_called()


if __name__ == '__main__':
    unittest.main()
