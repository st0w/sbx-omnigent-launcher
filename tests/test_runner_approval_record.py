"""Reading the record that approves a plan by its digest.

Run: python -m unittest tests.test_runner_approval_record
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from sbx_omnigent.runner.plan_approval import approval_record
from sbx_omnigent.runner.plan_approval.approval_record import (
    RecordRefused,
    approval_path,
    take,
)
from sbx_omnigent.runner.status import plan_digest

DIGEST = plan_digest('THE PLAN')


class _Case(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.runs = Path(tmp.name).resolve()
        self.path = approval_path(str(self.runs), 'm6')

    def write(self, data: object, *, mode: int = 0o600) -> None:
        text = data if isinstance(data, str) else json.dumps(data)
        Path(self.path).write_text(text, encoding='utf-8')
        os.chmod(self.path, mode)

    def refused(self) -> str:
        with self.assertRaises(RecordRefused) as caught:
            take(self.path)
        self.assertFalse(os.path.lexists(self.path))  # used up anyway
        return str(caught.exception)


class TestTake(_Case):
    def test_no_record_is_nothing(self) -> None:
        self.assertIsNone(take(self.path))

    def test_a_record_is_read_and_removed(self) -> None:
        self.write({'version': 1, 'digest': DIGEST})
        record = take(self.path)
        assert record is not None
        self.assertEqual((record.digest, record.phrase), (DIGEST, 'APPROVED'))
        self.assertFalse(os.path.exists(self.path))

    def test_approved_as_is_is_read(self) -> None:
        self.write({'digest': DIGEST, 'phrase': 'APPROVED AS IS'})
        record = take(self.path)
        assert record is not None
        self.assertEqual(record.phrase, 'APPROVED AS IS')

    def test_a_record_replaced_while_it_is_read_is_kept(self) -> None:
        # Only the record read is removed, never one written since.
        self.write({'digest': DIGEST})
        check = approval_record._check_owner

        def replaced(info: os.stat_result) -> None:
            os.rename(self.path, f'{self.path}.old')
            self.write({'digest': DIGEST})
            check(info)

        with mock.patch.object(approval_record, '_check_owner', replaced):
            self.assertIsNotNone(take(self.path))
        self.assertTrue(os.path.exists(self.path))


class TestRefused(_Case):
    def test_text_that_is_not_json(self) -> None:
        self.write('not json')
        self.assertIn('not an approval record', self.refused())

    def test_an_unknown_key(self) -> None:
        self.write({'digest': DIGEST, 'extra': True})
        self.refused()

    def test_a_digest_of_another_shape(self) -> None:
        for digest in ('sha256:abc', DIGEST.upper(), f'md5:{"0" * 32}'):
            with self.subTest(digest=digest):
                self.write({'digest': digest})
                self.refused()

    def test_a_missing_digest(self) -> None:
        self.write({'phrase': 'APPROVED'})
        self.refused()

    def test_a_digest_that_is_not_text(self) -> None:
        self.write({'digest': 7})
        self.refused()

    def test_a_phrase_that_is_not_an_approval(self) -> None:
        self.write({'digest': DIGEST, 'phrase': 'LOOKS GOOD'})
        self.refused()

    def test_another_version(self) -> None:
        self.write({'version': 2, 'digest': DIGEST})
        self.refused()

    def test_a_record_too_large_to_be_one(self) -> None:
        self.write({'digest': DIGEST, 'pad': 'x' * 5000})
        self.assertIn('too large', self.refused())

    def test_a_record_others_can_write(self) -> None:
        for mode in (0o620, 0o602, 0o666):
            with self.subTest(mode=oct(mode)):
                self.write({'digest': DIGEST}, mode=mode)
                self.assertIn('writable by no one else', self.refused())

    def test_a_link_is_removed_not_followed(self) -> None:
        target = self.runs / 'elsewhere.json'
        target.write_text(json.dumps({'digest': DIGEST}), encoding='utf-8')
        os.symlink(target, self.path)
        self.refused()
        self.assertTrue(target.exists())

    def test_a_folder_in_its_place_is_refused_and_left(self) -> None:
        os.mkdir(self.path)
        with self.assertRaises(RecordRefused):
            take(self.path)
        self.assertTrue(os.path.isdir(self.path))


if __name__ == '__main__':
    unittest.main()
