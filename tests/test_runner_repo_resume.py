"""A run whose pipeline was read from its repository, found to resume.

Run: python -m unittest tests.test_runner_repo_resume
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import click

from sbx_omnigent.runner.pipeline_source import RECORD, PipelineSource
from sbx_omnigent.runner.repo_resume import find_resumed, read_resumed

_REPO = 'https://github.com/o/r'
_PATH = 'omnigent/pipeline.yaml'
_COMMIT = 'c' * 40


def _source(**changed: str) -> PipelineSource:
    fields = {
        'repo': _REPO, 'path': _PATH, 'branch': 'main', 'commit': _COMMIT,
    }
    return PipelineSource.model_validate({**fields, **changed})


class _RunsCase(unittest.TestCase):
    """A run root whose ``runs`` folder holds pipelines' runs."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = tmp.name

    def keep(
        self, pipeline: str, run: str, source: PipelineSource | bytes
    ) -> None:
        folder = Path(self.base) / 'runs' / pipeline / run
        folder.mkdir(parents=True)
        raw = source if isinstance(source, bytes) else (
            source.model_dump_json().encode()
        )
        (folder / RECORD).write_bytes(raw)

    def refused(self, run: str = 'm6') -> str:
        with self.assertRaises(click.ClickException) as caught:
            find_resumed(self.base, run, _REPO, _PATH)
        return caught.exception.format_message()


class TestFindingIt(_RunsCase):
    def test_the_run_is_found_under_its_pipeline(self) -> None:
        self.keep('app', 'm6', _source())
        self.assertEqual(
            find_resumed(self.base, 'm6', _REPO, _PATH), ('app', _source())
        )

    def test_another_spelling_of_the_repository_matches(self) -> None:
        self.keep('app', 'm6', _source(repo=f'{_REPO}.git'))
        self.assertEqual(
            find_resumed(self.base, 'm6', _REPO, _PATH)[0], 'app'
        )

    def test_runs_of_other_repositories_and_paths_are_passed_over(
        self,
    ) -> None:
        self.keep('other', 'm6', _source(repo='https://github.com/o/x'))
        self.keep('docs', 'm6', _source(path='docs/pipeline.yaml'))
        self.keep('app', 'm6', _source())
        self.assertEqual(
            find_resumed(self.base, 'm6', _REPO, _PATH)[0], 'app'
        )

    def test_a_run_with_no_record_is_passed_over(self) -> None:
        (Path(self.base) / 'runs' / 'cfile' / 'm6').mkdir(parents=True)
        self.keep('app', 'm6', _source())
        self.assertEqual(
            find_resumed(self.base, 'm6', _REPO, _PATH)[0], 'app'
        )


class TestRefusals(_RunsCase):
    def test_no_runs_at_all(self) -> None:
        self.assertIn('no run of that id', self.refused())

    def test_no_run_of_that_id(self) -> None:
        self.keep('app', 'm5', _source())
        self.assertIn('no run of that id', self.refused())

    def test_a_run_of_another_path(self) -> None:
        self.keep('app', 'm6', _source(path='docs/pipeline.yaml'))
        self.assertIn('resumed with -c', self.refused())

    def test_two_pipelines_with_the_run(self) -> None:
        self.keep('app', 'm6', _source())
        self.keep('renamed', 'm6', _source())
        self.assertIn('app, renamed', self.refused())

    def test_a_record_the_launcher_did_not_write(self) -> None:
        for raw in (b'{}', b'not json', b'{"repo": 1}', b'\xff'):
            with self.subTest(raw=raw):
                self.setUp()
                self.keep('app', 'm6', raw)
                self.assertIn('not a record', self.refused())

    def test_an_invalid_run_id(self) -> None:
        for run in ('../m6', 'a/b', ''):
            with self.subTest(run=run):
                self.assertIn('run id', self.refused(run))


class TestReadingIt(_RunsCase):
    def setUp(self) -> None:
        super().setUp()
        self.keep('app', 'm6', _source())
        self.found = mock.Mock(name='found')
        self.found.config.name = 'app'
        self.read = mock.Mock(return_value=self.found)
        echo = mock.patch('click.echo')
        echo.start()
        self.addCleanup(echo.stop)

    def resume(self) -> object:
        return read_resumed(
            '/mirrors/r.git', self.base, 'm6', _REPO, _PATH, read=self.read
        )

    def test_it_is_read_at_the_recorded_commit(self) -> None:
        self.assertIs(self.resume(), self.found)
        self.read.assert_called_once_with(
            '/mirrors/r.git', _REPO, _PATH, at=_COMMIT
        )

    def test_a_pipeline_named_otherwise_is_refused_and_released(
        self,
    ) -> None:
        self.found.config.name = 'other'
        with self.assertRaisesRegex(click.ClickException, "'other'"):
            self.resume()
        self.found.release.assert_called_once_with()


if __name__ == '__main__':
    unittest.main()
