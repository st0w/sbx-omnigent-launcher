"""Where a run's pipeline was read, as its folder keeps it.

Run: python -m unittest tests.test_pipeline_source
"""

from __future__ import annotations

import unittest
from unittest import mock

from pydantic import ValidationError

from sbx_omnigent.runner.errors import PipelineRunError
from sbx_omnigent.runner.pipeline_source import RECORD, PipelineSource

_FIELDS: dict[str, object] = {
    'repo': 'https://github.com/o/r',
    'path': 'omnigent/pipeline.yaml',
    'branch': 'main',
    'commit': 'a' * 40,
}


def _source(**changed: object) -> PipelineSource:
    return PipelineSource.model_validate({**_FIELDS, **changed})


class TestTheRecord(unittest.TestCase):
    def test_what_is_written_reads_back_the_same(self) -> None:
        source = _source()
        self.assertEqual(
            PipelineSource.model_validate_json(source.model_dump_json()),
            source,
        )

    def test_anything_else_is_refused(self) -> None:
        for key, value in (
            ('repo', '/srv/checkout'),
            ('repo', 'https://example.com/o/r'),
            ('repo', 7),
            ('path', ''),
            ('branch', ''),
            ('branch', 'a b'),
            ('commit', 'A' * 40),
            ('commit', 'a' * 39),
            ('commit', '--upload-pack=x'),
            ('commit', None),
            ('extra', 'key'),
        ):
            with (
                self.subTest(key=key, value=value),
                self.assertRaises(ValidationError),
            ):
                _source(**{key: value})

    def test_a_missing_key_is_refused(self) -> None:
        fields = dict(_FIELDS)
        del fields['commit']
        with self.assertRaises(ValidationError):
            PipelineSource.model_validate(fields)


class TestTheStart(unittest.TestCase):
    def setUp(self) -> None:
        self.git = mock.Mock(return_value='')
        self.worktrees = mock.Mock(name='worktrees')
        self.worktrees.write_run_artifact.return_value = True

    def test_the_branch_is_pointed_at_the_commit(self) -> None:
        _source().start('/runs/r1/repo', self.worktrees, 'r1', git=self.git)
        self.git.assert_called_once_with([
            'git', '-C', '/runs/r1/repo', 'update-ref', 'refs/heads/main',
            'a' * 40,
        ])

    def test_the_record_goes_in_the_runs_folder(self) -> None:
        _source().start('/runs/r1/repo', self.worktrees, 'r1', git=self.git)
        run_id, name, _text = self.worktrees.write_run_artifact.call_args.args
        self.assertEqual((run_id, name), ('r1', RECORD))

    def test_a_record_not_written_fails_the_run(self) -> None:
        self.worktrees.write_run_artifact.return_value = False
        with self.assertRaisesRegex(PipelineRunError, 'resumed'):
            _source().start(
                '/runs/r1/repo', self.worktrees, 'r1', git=self.git
            )


if __name__ == '__main__':
    unittest.main()
