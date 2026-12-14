"""Where a run's lasting records live: under its pipeline's name.

Run: python -m unittest tests.test_record_paths
"""

from __future__ import annotations

import unittest
from unittest import mock

import click

from sbx_omnigent.record_paths import (
    METRICS_DIR,
    RETAINED_DIR,
    RecordPaths,
)
from sbx_omnigent.runner import cli
from sbx_omnigent.runner.records.judging import retained_bundle_ref
from sbx_omnigent.worktrees import WorktreeManager

_CANON = '/srv/canon'


def _manager(pipeline: str | None) -> WorktreeManager:
    return WorktreeManager(
        canonical_root=_CANON, worktree_root='/srv/wt', pipeline=pipeline,
    )


class TestRecordPaths(unittest.TestCase):
    def test_metrics_are_filed_under_the_pipeline(self) -> None:
        self.assertEqual(
            RecordPaths(_CANON, 'app').metrics('m6'),
            f'{_CANON}/{METRICS_DIR}/app/m6.jsonl',
        )

    def test_bundles_are_filed_under_the_pipeline(self) -> None:
        self.assertEqual(
            RecordPaths(_CANON, 'app').retained_bundle('m6', 'impl-b'),
            f'{_CANON}/{RETAINED_DIR}/app/m6/impl-b.bundle',
        )

    def test_without_a_pipeline_the_old_layout_stays(self) -> None:
        paths = RecordPaths(_CANON)
        self.assertEqual(
            (paths.metrics('m6'), paths.retained_bundle('m6', 'x')),
            (
                f'{_CANON}/{METRICS_DIR}/m6.jsonl',
                f'{_CANON}/{RETAINED_DIR}/m6/x.bundle',
            ),
        )


class TestTheManager(unittest.TestCase):
    def test_two_pipelines_keep_one_run_ids_records_apart(self) -> None:
        app, data = _manager('app'), _manager('data')
        self.assertNotEqual(
            app.retained_bundle_path('m6', 'impl-b'),
            data.retained_bundle_path('m6', 'impl-b'),
        )
        self.assertNotEqual(app.metrics_path('m6'), data.metrics_path('m6'))

    def test_a_manager_with_no_pipeline_keeps_the_old_layout(self) -> None:
        self.assertEqual(
            _manager(None).metrics_path('m6'),
            f'{_CANON}/{METRICS_DIR}/m6.jsonl',
        )

    def test_an_unsafe_pipeline_name_is_refused(self) -> None:
        for name in ('', '..', 'a/b', '../etc', 'a b'):
            with self.subTest(name=name), \
                    self.assertRaises(click.ClickException):
                _manager(name)

    def test_unsafe_run_and_node_ids_are_still_refused(self) -> None:
        mgr = _manager('app')
        for call in (
            lambda: mgr.metrics_path('../x'),
            lambda: mgr.retained_bundle_path('m6', '../x'),
            lambda: mgr.retained_bundle_path('a/b', 'x'),
        ):
            with self.subTest(), self.assertRaises(click.ClickException):
                call()

    def test_the_runner_files_its_records_under_its_pipeline(self) -> None:
        config = mock.Mock(base_branch='main')
        config.name = 'app'
        mgr = cli._worktree_manager(
            config, canonical_root=_CANON, worktree_root='/srv/wt',
            publish_token=None, access=None,
        )
        self.assertEqual(
            mgr.metrics_path('m6'), f'{_CANON}/{METRICS_DIR}/app/m6.jsonl',
        )


class TestThePublishedReference(unittest.TestCase):
    def test_it_names_the_pipeline_and_no_host_folder(self) -> None:
        path = _manager('app').retained_bundle_path('m6', 'impl-b')
        self.assertEqual(
            retained_bundle_ref(path),
            f'{RETAINED_DIR}/app/m6/impl-b.bundle',
        )


if __name__ == '__main__':
    unittest.main()
