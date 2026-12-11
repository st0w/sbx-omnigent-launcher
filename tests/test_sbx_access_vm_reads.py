"""A runner reading its agents' VMs with its own sbx."""

from __future__ import annotations

import unittest
from unittest import mock

from sbx_omnigent import guest_log, harness_versions, pane
from sbx_omnigent.sbx_access.access import DirectAccess
from sbx_omnigent.sbx_access.vm_reads import LocalReads


class TestLocalReads(unittest.TestCase):
    def test_the_pane(self) -> None:
        with mock.patch.object(pane, 'capture_pane', return_value='x') as read:
            self.assertEqual(LocalReads().pane('managed-1'), 'x')
        read.assert_called_once_with('managed-1')

    def test_the_versions(self) -> None:
        with mock.patch.object(
            harness_versions, 'read_versions', return_value={'agy': '1.5.20'}
        ) as read:
            self.assertEqual(
                LocalReads().versions('managed-1'), {'agy': '1.5.20'}
            )
        read.assert_called_once_with('managed-1')

    def test_only_the_phrase_a_runner_log_shows(self) -> None:
        log = 'token=abc\nERROR 401 Unauthorized from upstream\n'
        with mock.patch.object(
            guest_log, 'read_runner_log', return_value=log
        ) as read:
            self.assertEqual(
                LocalReads().auth_failure('managed-1'), '401 unauthorized'
            )
        read.assert_called_once_with('managed-1')

    def test_a_clean_log_shows_none(self) -> None:
        with mock.patch.object(
            guest_log, 'read_runner_log', return_value='all fine'
        ):
            self.assertIsNone(LocalReads().auth_failure('managed-1'))

    def test_no_read_raises(self) -> None:
        boom = RuntimeError('boom')
        with mock.patch.object(pane, 'capture_pane', side_effect=boom), \
                mock.patch.object(
                    harness_versions, 'read_versions', side_effect=boom
                ), \
                mock.patch.object(
                    guest_log, 'read_runner_log', side_effect=boom
                ):
            reads = LocalReads()
            self.assertIsNone(reads.pane('managed-1'))
            self.assertEqual(reads.versions('managed-1'), {})
            self.assertIsNone(reads.auth_failure('managed-1'))


class TestARunnerThatRunsSbx(unittest.TestCase):
    def test_reads_with_its_own_sbx(self) -> None:
        self.assertIsInstance(
            DirectAccess('/nonexistent/root').vm_reads(), LocalReads
        )


if __name__ == '__main__':
    unittest.main()
