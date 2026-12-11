"""The run's own VMs wait for room on the host's VM budget.

The egress check and an image build, before the run, and the verify
gate during it, each create and remove their own sandbox. The runner
refuses to start at all without a budget.

Run: python -m unittest tests.test_runner_vm_room_preflight
"""

from __future__ import annotations

import contextlib
import io
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import click

from sbx_omnigent import egress, image, sbx_cli
from sbx_omnigent.pipeline.load import load_pipeline
from sbx_omnigent.pipeline.model import PipelineConfig
from sbx_omnigent.runner.preflight import sandbox as preflight_sandbox
from sbx_omnigent.runner.preflight.egress import preflight_egress
from sbx_omnigent.runner.run import PipelineRunner
from sbx_omnigent.sbx_access.access import DirectAccess
from sbx_omnigent.sbx_access.client import ServiceAccess
from sbx_omnigent.sbx_access.recipes import ImageStatus
from sbx_omnigent.verify import VerifyOutcome
from sbx_omnigent.vm_budget import folders, leases, record
from sbx_omnigent.vm_budget.leases import Lease
from sbx_omnigent.vm_budget.ledger import Ledger
from sbx_omnigent.vm_budget.record import Budget
from sbx_omnigent.vm_budget.sizes import GIB
from tests.support.sbx_vms import direct_access
from tests.support.vm_host import mine, pretend_host_memory

_PIPELINE = """\
name: app
repo: ./proj
publish: local
task: |
  add parse_ports
egress: [crates.io]
image:
  from: example.invalid/host:1
  setup: make toolchain
  memory: 6g
verify:
  command: make test
  memory: 3g
agents:
  build: {template: coder}
stages:
  - {id: build, run: build, write: true}
"""


class _Budgeted(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.wt = str(self.root)
        pretend_host_memory(self, 64)
        record.publish(self.wt, Budget(budget=8 * GIB, session_vm=4 * GIB))
        self.top = os.path.join(self.wt, record.FOLDER)
        self.folder = folders.own(self.top, os.geteuid())
        self.ledger = Ledger(self.wt, listed=mine, say=lambda _s: None)
        (self.root / 'pipeline.yaml').write_text(_PIPELINE, encoding='utf-8')
        self.config: PipelineConfig = load_pipeline(
            self.root / 'pipeline.yaml'
        )

    def held(self) -> dict[str, Lease]:
        return leases.read_all(self.folder)


class TestTheSbxPreflight(_Budgeted):
    def _answering(self) -> contextlib.AbstractContextManager[object]:
        return mock.patch.object(
            sbx_cli.subprocess, 'run',
            return_value=subprocess.CompletedProcess(['sbx'], 0, '', ''),
        )

    def test_a_published_budget_lets_the_run_start(self) -> None:
        with self._answering():
            preflight_sandbox.preflight_sbx(self.ledger, DirectAccess(self.wt))

    def test_no_budget_says_to_restart_the_server(self) -> None:
        os.unlink(os.path.join(self.top, record.RECORD))
        with self._answering(), self.assertRaises(
            click.ClickException
        ) as caught:
            preflight_sandbox.preflight_sbx(self.ledger, DirectAccess(self.wt))
        self.assertIn('Restart the server', caught.exception.message)


class TestTheEgressCheck(_Budgeted):
    def _check(self, **kw: object) -> list[dict[str, object]]:
        seen: list[dict[str, object]] = []

        def check(**kwargs: object) -> tuple[egress.HostVerdict, ...]:
            seen.append({'leases': self.held(), **kwargs})
            return (egress.HostVerdict('crates.io', True, ''),)

        with mock.patch.object(egress, 'check_declared_hosts', check), \
                contextlib.redirect_stdout(io.StringIO()):
            preflight_egress(
                self.config, direct_access(self.wt), run_id='r1', **kw
            )
        return seen

    def test_its_sandbox_is_charged_one_gibibyte(self) -> None:
        (call,) = self._check(vm_budget=self.ledger)
        lease = call['leases'][f'vm-{call["name"]}.json']
        self.assertEqual(lease.memory, 1 * GIB)

    def test_without_a_budget_it_still_checks(self) -> None:
        (call,) = self._check()
        self.assertEqual(call['leases'], {})

    def test_its_sandbox_is_made_that_size(self) -> None:
        runs: list[list[str]] = []

        def sbx(argv: list[str], **_kw: object) -> object:
            runs.append(argv)
            return subprocess.CompletedProcess(argv, 0, '{}', '')

        with contextlib.suppress(egress.EgressCheckError):
            egress.check_declared_hosts(
                name='box', hosts=(), allowlist=(), image='img', runner=sbx,
            )
        self.assertIn(['--memory', egress.CHECK_MEMORY], [
            runs[0][i:i + 2] for i in range(len(runs[0]))
        ])

    def test_a_check_that_can_never_fit_refuses_the_run(self) -> None:
        record.publish(self.wt, Budget(budget=512 * 1024 * 1024,
                                       session_vm=512 * 1024 * 1024))
        with self.assertRaises(click.ClickException) as caught:
            self._check(vm_budget=self.ledger)
        self.assertIn('more than the whole VM budget',
                      caught.exception.message)


class TestTheEgressCheckThroughTheService(_Budgeted):
    """The service makes the VM; the runner sets room aside for it."""

    def _check(self) -> tuple[str, dict[str, Lease]]:
        seen: list[tuple[str, dict[str, Lease]]] = []

        def check(_access: ServiceAccess, **kwargs: str) -> tuple[
            egress.HostVerdict, ...
        ]:
            seen.append((kwargs['name'], self.held()))
            return (egress.HostVerdict('crates.io', True, ''),)

        access = ServiceAccess('/nonexistent/sbx.sock')
        with mock.patch.object(
            ServiceAccess, 'project', return_value='alpha'
        ), mock.patch.object(ServiceAccess, 'check_egress', check), \
                contextlib.redirect_stdout(io.StringIO()):
            preflight_egress(
                self.config, access, run_id='r1', vm_budget=self.ledger
            )
        (only,) = seen
        return only

    def test_the_vm_is_named_for_the_project(self) -> None:
        name, _held = self._check()
        self.assertTrue(name.startswith('egress-check-alpha-r1-'))

    def test_room_is_claimed_for_it_by_name(self) -> None:
        name, held = self._check()
        (claim,) = held.values()
        self.assertEqual((claim.vm, claim.sandbox, claim.memory),
                         (name, None, 1 * GIB))

    def test_the_claim_is_gone_once_the_check_is_done(self) -> None:
        self._check()
        self.assertEqual(self.held(), {})


class TestTheImageBuild(_Budgeted):
    def _ensure(self) -> list[dict[str, Lease]]:
        seen: list[dict[str, Lease]] = []

        def build(**_kwargs: object) -> bool:
            seen.append(self.held())
            return True

        with mock.patch.object(image, 'image_built', return_value=False), \
                mock.patch.object(image, 'ensure_image', build), \
                contextlib.redirect_stdout(io.StringIO()):
            preflight_sandbox.ensure_pipeline_image(
                self.config, direct_access(self.wt), self.ledger
            )
        return seen

    def test_its_sandbox_is_charged_its_memory(self) -> None:
        (leased,) = self._ensure()
        (lease,) = leased.values()
        self.assertEqual(lease.memory, 6 * GIB)

    def test_a_build_that_can_never_fit_holds_no_lock(self) -> None:
        record.publish(self.wt, Budget(budget=5 * GIB, session_vm=4 * GIB))
        with self.assertRaises(click.ClickException), \
                contextlib.redirect_stdout(io.StringIO()):
            self._ensure()
        lock = image.try_build_lock(self.wt)
        self.assertIsNotNone(lock)
        if lock is not None:
            image.release_build_lock(lock)


class TestTheImageBuildThroughTheService(_Budgeted):
    """The service builds it; the runner sets room aside for it."""

    _TAG = 'localhost/omni-sbx-app:0123456789abcdef'

    def _ensure(self, *, built: bool = False) -> list[tuple[
        str, dict[str, Lease]
    ]]:
        seen: list[tuple[str, dict[str, Lease]]] = []

        def build(_access: ServiceAccess, **kwargs: str) -> str:
            seen.append((kwargs['name'], self.held()))
            return self._TAG

        access = ServiceAccess('/nonexistent/sbx.sock')
        with mock.patch.object(
            ServiceAccess, 'project', return_value='alpha'
        ), mock.patch.object(
            ServiceAccess, 'image_status',
            return_value=ImageStatus(self._TAG, built),
        ), mock.patch.object(ServiceAccess, 'build_image', build), \
                contextlib.redirect_stdout(io.StringIO()):
            tag = preflight_sandbox.ensure_pipeline_image(
                self.config, access, self.ledger
            )
        self.assertEqual(tag, self._TAG)
        return seen

    def test_the_vm_is_named_for_the_project(self) -> None:
        ((name, _held),) = self._ensure()
        self.assertTrue(name.startswith('image-build-alpha-app-'))

    def test_room_is_claimed_for_it_by_name(self) -> None:
        ((name, held),) = self._ensure()
        (claim,) = held.values()
        self.assertEqual((claim.vm, claim.sandbox, claim.memory),
                         (name, None, 6 * GIB))

    def test_the_claim_is_gone_once_it_is_built(self) -> None:
        self._ensure()
        self.assertEqual(self.held(), {})

    def test_a_built_image_sets_no_room_aside(self) -> None:
        self.assertEqual(self._ensure(built=True), [])


class TestTheVerifyGate(_Budgeted):
    def test_its_sandbox_is_charged_while_it_runs(self) -> None:
        runner = PipelineRunner(
            self.config, session_client=mock.Mock(),
            worktree_manager=mock.Mock(name='worktrees'), run_id='r1',
            agent_ids={'build': 'ag-build'}, swap_age_s=lambda: 0.0,
            vm_budget=self.ledger,
        )
        runner._wt.create_node_worktree.return_value = self.wt
        seen: list[dict[str, Lease]] = []

        def verification(**kwargs: object) -> VerifyOutcome:
            seen.append(self.held())
            return VerifyOutcome(
                ok=True, exit_code=0, output='', timed_out=False
            )

        assert self.config.verify is not None
        with mock.patch(
            'sbx_omnigent.verify.run_verification', verification
        ), contextlib.redirect_stdout(io.StringIO()):
            runner._gate._run('build', self.config.verify)
        (leased,) = seen
        (lease,) = leased.values()
        self.assertEqual(lease.memory, 3 * GIB)
        self.assertFalse(lease.created)

    def test_through_the_service_its_room_is_a_claim(self) -> None:
        access = ServiceAccess('/nonexistent/sbx.sock')
        runner = PipelineRunner(
            self.config, session_client=mock.Mock(),
            worktree_manager=mock.Mock(name='worktrees'), run_id='r1',
            agent_ids={'build': 'ag-build'}, swap_age_s=lambda: 0.0,
            vm_budget=self.ledger, access=access,
        )
        runner._wt.create_node_worktree.return_value = self.wt
        seen: list[tuple[str, dict[str, Lease]]] = []

        def gate(_access: ServiceAccess, **kwargs: object) -> VerifyOutcome:
            seen.append((str(kwargs['name']), self.held()))
            return VerifyOutcome(ok=True, exit_code=0, output='')

        assert self.config.verify is not None
        with mock.patch.object(
            ServiceAccess, 'project', return_value='alpha'
        ), mock.patch.object(ServiceAccess, 'run_gate', gate), \
                contextlib.redirect_stdout(io.StringIO()):
            runner._gate._run('build', self.config.verify)
        ((name, held),) = seen
        (claim,) = held.values()
        self.assertTrue(name.startswith('verify-alpha-'))
        self.assertEqual((claim.vm, claim.memory), (name, 3 * GIB))


if __name__ == '__main__':
    unittest.main()
