"""The harvester's log lines say when they were written.

Run: python -m unittest tests.test_agy_harvest_log
"""

from __future__ import annotations

import re
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from click.testing import CliRunner

from sbx_omnigent import agy

#: A line as :func:`agy.stamped_echo` writes it: the local time to the
#: second with its offset, a space, then the line.
_STAMPED = re.compile(
    r'^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d \[agy-harvest\] '
)

_EST = timezone(timedelta(hours=-5))


class TestAStampedLine(unittest.TestCase):
    def setUp(self) -> None:
        self.lines: list[str] = []

    def test_it_leads_with_the_time_and_its_offset(self) -> None:
        agy.stamped_echo(
            '[agy-harvest] cycle failed: x',
            now=lambda: datetime(2026, 11, 30, 11, 16, 3, 999, _EST),
            echo=self.lines.append,
        )
        self.assertEqual(
            self.lines,
            ['2026-11-30T11:16:03-05:00 [agy-harvest] cycle failed: x'],
        )

    def test_by_default_it_is_the_local_time_now(self) -> None:
        before = datetime.now().astimezone().replace(microsecond=0)
        agy.stamped_echo('[agy-harvest] x', echo=self.lines.append)
        after = datetime.now().astimezone()
        self.assertRegex(self.lines[0], _STAMPED)
        stamp = datetime.fromisoformat(self.lines[0].split(' ', 1)[0])
        self.assertTrue(before <= stamp <= after)

    def test_the_line_itself_is_unchanged(self) -> None:
        agy.stamped_echo(
            '[agy-harvest] RE-LOGIN REQUIRED: sign in again',
            echo=self.lines.append,
        )
        self.assertTrue(
            self.lines[0].endswith(
                ' [agy-harvest] RE-LOGIN REQUIRED: sign in again'
            )
        )


class TestTheHarvestCommand(unittest.TestCase):
    """What ``omni-sbx-agy harvest`` writes, the server's log too."""

    def setUp(self) -> None:
        # Never contend for the REAL lock: a harvester running on this
        # host would otherwise fail the suite.
        root = Path(tempfile.mkdtemp(prefix='agy-log-'))
        self.addCleanup(shutil.rmtree, root, True)
        lock = mock.patch.object(agy, 'HARVEST_LOCK', root / 'h.lock')
        lock.start()
        self.addCleanup(lock.stop)

    def invoke(self, *args: str) -> str:
        result = CliRunner().invoke(agy.cli, ['harvest', *args])
        self.assertEqual(result.exit_code, 0, result.output)
        return result.output

    def test_the_loop_stamps_every_line(self) -> None:
        with mock.patch.object(
            agy.Harvester, 'run_forever', autospec=True,
            side_effect=lambda harvester: harvester.echo(
                '[agy-harvest] cycle failed: net down'
            ),
        ):
            output = self.invoke()
        self.assertRegex(output, _STAMPED)
        self.assertIn('cycle failed: net down', output)

    def test_a_single_cycle_is_stamped_too(self) -> None:
        with mock.patch.object(
            agy.Harvester, 'cycle_once', autospec=True,
            return_value='sha256:7cfb9337 len=260',
        ):
            output = self.invoke('--once')
        self.assertRegex(output, _STAMPED)
        self.assertIn('refreshed swap secret -> sha256:7cfb9337', output)


if __name__ == '__main__':
    unittest.main()
