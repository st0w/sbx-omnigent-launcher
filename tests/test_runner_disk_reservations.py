"""The disk check counts every run's reservation, not only its own.

Run: python -m unittest tests.test_runner_disk_reservations
"""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import click
from click.testing import CliRunner

from sbx_omnigent.pipeline.load import load_pipeline
from sbx_omnigent.pipeline.model import PipelineConfig
from sbx_omnigent.runner import cli
from sbx_omnigent.runner.preflight.disk import disk_need, preflight_disk
from sbx_omnigent.vm_budget import disk, folders, record
from sbx_omnigent.vm_budget.disk import DiskReservations
from sbx_omnigent.vm_budget.owner import Owner
from sbx_omnigent.vm_budget.record import Budget
from sbx_omnigent.vm_budget.sizes import GIB
from tests.support.host import isolate_from_host

GB = 1_000_000_000
ME = Owner(pid=100, start=1)
OTHER = Owner(pid=200, start=1)

#: One writer and one reviewer: 2 VMs and 1 build worktree at the
#: compiled defaults (3.5 GB and 4.0 GB), plus 5 GB headroom.
_PIPELINE = """\
name: app
repo: ./proj
publish: local
task: |
  add parse_ports
agents:
  build: {template: coder}
  sec: {template: security-reviewer}
stages:
  - {id: build, run: build, write: true}
  - {id: review, run: [sec], needs: [build], gate: consensus,
     on_block: build}
"""

#: What :data:`_PIPELINE` sets aside, and what it needs in all.
_OWN = 2 * 3_500_000_000 + 4 * GB
_NEEDED = _OWN + 5 * GB


class _Usage:
    """``shutil.disk_usage`` stand-in with a fixed free byte count."""

    def __init__(self, free: int) -> None:
        self.free = free

    def __call__(self, _path: Path) -> _Usage:
        return self


class _Case(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.orphan_advice = isolate_from_host(self, self.root).orphan_advice
        self.wt = str(self.root / 'w')
        record.publish(self.wt, Budget(budget=64 * GIB, session_vm=GIB))
        self.top = os.path.join(self.wt, record.FOLDER)
        self.folder = folders.own(self.top, os.geteuid())
        self.cfg_path = self.root / 'pipeline.yaml'
        self.cfg_path.write_text(_PIPELINE, encoding='utf-8')
        self.config: PipelineConfig = load_pipeline(self.cfg_path)
        self.running = {ME, OTHER}

    def reservations(self, me: Owner = ME) -> DiskReservations:
        return DiskReservations(
            self.wt, alive=lambda who, _uid: who in self.running, me=me
        )

    def other(self, size: int) -> None:
        self.reservations(OTHER).reserve(
            size, pipeline='proj', run='m7', free=None
        )

    def runs(self) -> list[str]:
        return sorted(r.run for r in disk.read_all(self.folder).values())


class TestDiskNeed(_Case):
    def test_the_reservation_leaves_out_the_headroom(self) -> None:
        need = disk_need(self.config)
        self.assertEqual((need.size, need.headroom), (_OWN, 5 * GB))


class TestPreflightWithReservations(_Case):
    def test_a_run_that_fits_records_its_reservation(self) -> None:
        preflight_disk(
            self.config, usage=_Usage(_NEEDED),
            reservations=self.reservations(), run='r1',
        )
        (held,) = disk.read_all(self.folder).values()
        self.assertEqual(
            (held.size, held.pipeline, held.run), (_OWN, 'app', 'r1')
        )

    def test_another_runs_reservation_is_not_free(self) -> None:
        self.other(30 * GB)
        with self.assertRaises(click.ClickException) as caught:
            preflight_disk(
                self.config, usage=_Usage(_NEEDED + 30 * GB - 1),
                reservations=self.reservations(), run='r1',
            )
        msg = caught.exception.format_message()
        self.assertIn('proj/m7 (30.0 GB)', msg)
        self.assertIn('30.0 GB of it set aside by 1 other run', msg)
        self.assertIn('--skip-disk-check', msg)
        self.assertEqual(self.runs(), ['m7'])

    def test_it_starts_beside_another_run_with_room_for_both(self) -> None:
        self.other(30 * GB)
        preflight_disk(
            self.config, usage=_Usage(_NEEDED + 30 * GB),
            reservations=self.reservations(), run='r1',
        )
        self.assertEqual(self.runs(), ['m7', 'r1'])

    def test_a_refusal_with_no_other_run_names_none(self) -> None:
        with self.assertRaises(click.ClickException) as caught:
            preflight_disk(
                self.config, usage=_Usage(_NEEDED - 1),
                reservations=self.reservations(), run='r1',
            )
        self.assertNotIn('set aside', caught.exception.format_message())

    def test_the_orphan_advice_is_kept(self) -> None:
        self.orphan_advice.return_value = '3 leaked guest disk(s)'
        with self.assertRaises(click.ClickException) as caught:
            preflight_disk(
                self.config, usage=_Usage(0),
                reservations=self.reservations(), run='r1',
            )
        self.assertIn(
            '3 leaked guest disk(s)', caught.exception.format_message()
        )

    def test_unchecked_it_reserves_without_measuring(self) -> None:
        self.other(30 * GB)
        preflight_disk(
            self.config,
            usage=mock.Mock(side_effect=AssertionError('measured')),
            reservations=self.reservations(), run='r1', check=False,
        )
        self.assertEqual(self.runs(), ['m7', 'r1'])

    def test_the_run_defaults_to_the_pipeline_name(self) -> None:
        preflight_disk(
            self.config, usage=_Usage(_NEEDED),
            reservations=self.reservations(),
        )
        self.assertEqual(self.runs(), ['app'])

    def test_a_budget_folder_it_cannot_use_is_refused_in_its_words(
        self,
    ) -> None:
        shutil.rmtree(self.top)
        with self.assertRaises(click.ClickException) as caught:
            preflight_disk(
                self.config, usage=_Usage(_NEEDED),
                reservations=self.reservations(), run='r1',
            )
        self.assertIn(
            'cannot set disk aside', caught.exception.format_message()
        )


class TestTheCliReserves(_Case):
    def invoke(self, *extra: str) -> tuple[int, str, mock.MagicMock]:
        with mock.patch.object(cli, 'preflight_sbx'), \
                mock.patch.object(cli, 'preflight_disk') as guard, \
                mock.patch.object(cli, 'ensure_agy_harvester'), \
                mock.patch.object(cli, 'ensure_pipeline_image'), \
                mock.patch.object(cli, '_drive'):
            res = CliRunner().invoke(cli.main, [
                '-c', str(self.cfg_path),
                '--canonical-root', str(self.root / 'c'),
                '--worktree-root', self.wt,
                '--run-id', 'r1',
                *extra,
            ])
        return res.exit_code, res.output, guard

    def test_it_passes_the_hosts_reservations_and_the_run(self) -> None:
        code, out, guard = self.invoke()
        self.assertEqual(code, 0, out)
        kwargs = guard.call_args.kwargs
        self.assertIsInstance(kwargs['reservations'], DiskReservations)
        self.assertEqual(kwargs['run'], 'r1')
        self.assertTrue(kwargs['check'])

    def test_skipping_the_check_still_reserves(self) -> None:
        code, out, guard = self.invoke('--skip-disk-check')
        self.assertEqual(code, 0, out)
        self.assertFalse(guard.call_args.kwargs['check'])

    def test_the_reservation_is_released_when_the_run_ends(self) -> None:
        with mock.patch.object(DiskReservations, 'release') as release:
            code, out, _guard = self.invoke()
        self.assertEqual(code, 0, out)
        release.assert_called_once_with()

    def test_it_is_released_when_the_run_fails(self) -> None:
        with mock.patch.object(DiskReservations, 'release') as release, \
                mock.patch.object(cli, 'preflight_sbx'), \
                mock.patch.object(cli, 'preflight_disk'), \
                mock.patch.object(cli, 'ensure_agy_harvester'), \
                mock.patch.object(cli, 'ensure_pipeline_image'), \
                mock.patch.object(
                    cli, '_drive', side_effect=RuntimeError('boom')
                ):
            res = CliRunner().invoke(cli.main, [
                '-c', str(self.cfg_path),
                '--canonical-root', str(self.root / 'c'),
                '--worktree-root', self.wt,
            ])
        self.assertIsInstance(res.exception, RuntimeError)
        release.assert_called_once_with()


if __name__ == '__main__':
    unittest.main()
