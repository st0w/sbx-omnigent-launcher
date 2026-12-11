"""A run reads sbx's host through its access: the disk, and agy."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import click

from sbx_omnigent import disk_metrics
from sbx_omnigent.pipeline.load import load_pipeline
from sbx_omnigent.pipeline.model import PipelineConfig
from sbx_omnigent.runner.preflight.disk import preflight_disk
from sbx_omnigent.runner.preflight.served_agy import require_served_agy
from sbx_omnigent.runner.run import PipelineRunner
from sbx_omnigent.sbx_access.access import DirectAccess
from sbx_omnigent.sbx_access.client import ServiceAccess
from sbx_omnigent.sbx_access.host_facts import LocalHost
from sbx_omnigent.vm_budget.record import BudgetError

_GB = 1_000_000_000

_PIPELINE = """\
name: app
repo: /nonexistent/repo
agents:
  build: {{template: coder, model: claude-sonnet-5}}
{extra}stages:
  - {{id: build, run: build, write: true}}
"""

_AGY = (
    '  plan: {template: planner, harness: antigravity-native, '
    'model: gemini-3.8-flash-high}\n'
)


def _config(extra: str = '') -> PipelineConfig:
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / 'pipeline.yaml'
        path.write_text(_PIPELINE.format(extra=extra), encoding='utf-8')
        return load_pipeline(path)


class _Host:
    """sbx's host, faked; counts every look."""

    def __init__(self) -> None:
        self.free = 500 * _GB
        self.free_error: BudgetError | None = None
        self.ages: list[float | None] = [60.0]
        self.running = True
        self.asked: list[str] = []

    def free_bytes(self) -> int:
        self.asked.append('free')
        if self.free_error is not None:
            raise self.free_error
        return self.free

    def store_layers(self) -> tuple[int, int]:
        self.asked.append('layers')
        return 4, 8 * _GB

    def leaked(self) -> str | None:
        self.asked.append('leaked')
        return 'Note: 2 leaked guest disk image(s)'

    def harvest_age_s(self) -> float | None:
        self.asked.append('age')
        return self.ages.pop(0) if len(self.ages) > 1 else self.ages[0]

    def harvester_running(self) -> bool:
        self.asked.append('running')
        return self.running


class TestTheDiskCheck(unittest.TestCase):
    def test_it_measures_where_the_host_keeps_vms(self) -> None:
        host = _Host()
        preflight_disk(
            _config(), host=host,
            usage=mock.Mock(side_effect=AssertionError('measured here')),
        )
        self.assertEqual(host.asked, ['free'])

    def test_a_refusal_names_the_hosts_leaked_images(self) -> None:
        host = _Host()
        host.free = 1
        with self.assertRaises(click.ClickException) as caught:
            preflight_disk(_config(), host=host)
        self.assertIn('2 leaked guest disk image(s)', caught.exception.message)

    def test_free_space_it_cannot_learn_refuses(self) -> None:
        host = _Host()
        host.free_error = BudgetError('the sbx service: down')
        with self.assertRaises(BudgetError):
            preflight_disk(_config(), host=host)


class TestTheServedHarvest(unittest.TestCase):
    def setUp(self) -> None:
        echo = mock.patch.object(click, 'echo')
        self.echo = echo.start()
        self.addCleanup(echo.stop)
        self.host = _Host()
        self.slept: list[float] = []

    def require(self, extra: str = _AGY) -> None:
        require_served_agy(
            _config(extra), self.host, deadline_s=6.0, poll_s=2.0,
            sleep=self.slept.append,
        )

    def test_a_pipeline_without_agy_asks_nothing(self) -> None:
        self.require('')
        self.assertEqual(self.host.asked, [])

    def test_a_running_harvester_with_a_fresh_token(self) -> None:
        self.require()
        self.assertEqual(self.slept, [])

    def test_no_harvester_refuses_and_none_is_started(self) -> None:
        self.host.running = False
        with self.assertRaises(click.ClickException) as caught:
            self.require()
        said = caught.exception.message
        self.assertIn('no harvester is running as that user', said)
        self.assertIn('agent(s) plan', said)
        self.assertEqual(self.host.asked, ['running'])

    def test_a_stale_token_is_waited_for(self) -> None:
        self.host.ages = [None, 9999.0, 30.0]
        self.require()
        self.assertEqual(self.slept, [2.0, 2.0])

    def test_a_token_that_stays_stale_refuses_at_the_deadline(self) -> None:
        self.host.ages = [9999.0]
        with self.assertRaises(click.ClickException) as caught:
            self.require()
        self.assertIn('did not go fresh within 6s', caught.exception.message)
        self.assertEqual(self.slept, [2.0, 2.0, 2.0])


class TestTheRunsHost(unittest.TestCase):
    def runner(self, access: object, **kw: object) -> PipelineRunner:
        return PipelineRunner(
            _config(), session_client=mock.Mock(),
            worktree_manager=mock.Mock(), run_id='r1',
            agent_ids={'build': 'ag-build'}, access=access, **kw,
        )

    def test_through_the_service_the_service_is_asked(self) -> None:
        access = ServiceAccess('/nonexistent/sbx.sock')
        self.assertIs(self.runner(access)._host, access.host())

    def test_a_runner_that_runs_sbx_reads_its_own(self) -> None:
        runner = self.runner(DirectAccess('/nonexistent/root'))
        self.assertIsInstance(runner._host, LocalHost)
        self.assertIsInstance(self.runner(None)._host, LocalHost)

    def test_each_agy_turn_checks_the_harvest_the_access_reads(self):
        access = mock.Mock()
        access.host.return_value = host = _Host()
        runner = self.runner(access)
        self.assertEqual(runner._driver._swap_age_s(), 60.0)
        self.assertEqual(host.asked, ['age'])

    def test_the_disk_metrics_read_the_access_host(self) -> None:
        access = mock.Mock()
        access.host.return_value = _Host()
        runner = self.runner(access, swap_age_s=lambda: 0.0)
        with mock.patch.object(
            disk_metrics, 'enabled', return_value=True
        ), mock.patch.object(
            disk_metrics, 'sample', return_value=[]
        ) as sample:
            runner._sample_disk('e')
        kwargs = sample.call_args.kwargs
        self.assertEqual(kwargs['store_layers'], (4, 8 * _GB))
        self.assertEqual(kwargs['free'](), 500 * _GB)


if __name__ == '__main__':
    unittest.main()
