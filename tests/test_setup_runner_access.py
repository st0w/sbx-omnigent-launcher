"""
How ``setup-runner.sh`` proves each user reaches what it needs.

Its ``can`` function asks the kernel, through ``os.access``, rather
than ``/usr/bin/test``: Rust coreutils' ``test`` reads only the mode
bits, so it said no to a run root an ACL entry let the server's user
write. The function runs here as this user, with ``runuser`` replaced
by a stand-in that runs the command unchanged. Run from the repository
root.
"""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

_SETUP = Path('deploy/host/setup-runner.sh')

#: A stand-in for ``runuser -u <user> --``: drops those three words.
_RUNUSER = 'runuser() { shift 3; "$@"; }\n'


def _can_function() -> str:
    """The script's ``can`` function, as its text."""
    text = _SETUP.read_text()
    found = re.search(r'^can\(\) \{\n.*?^\}\n', text, re.M | re.S)
    if found is None:
        raise AssertionError(f'{_SETUP} defines no can()')
    return found.group(0)


@unittest.skipIf(os.geteuid() == 0, 'root may use any path')
class TestCan(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.top = Path(tmp.name)

    def can(self, modes: str, path: Path) -> int:
        script = f'{_RUNUSER}{_can_function()}can someone "$1" "$2"\n'
        return subprocess.run(
            ['/bin/bash', '-c', script, 'can', modes, str(path)],
            capture_output=True, text=True, check=False, timeout=60,
        ).returncode

    def folder(self, mode: int) -> Path:
        path = self.top / f'folder-{mode:o}'
        path.mkdir()
        path.chmod(mode)
        self.addCleanup(path.chmod, 0o700)
        return path

    def test_a_folder_it_may_write_passes(self) -> None:
        self.assertEqual(self.can('wx', self.folder(0o700)), 0)

    def test_a_folder_it_may_only_read_fails_for_writing(self) -> None:
        folder = self.folder(0o500)
        self.assertEqual(self.can('rx', folder), 0)
        self.assertEqual(self.can('wx', folder), 1)

    def test_every_mode_asked_must_be_allowed(self) -> None:
        self.assertEqual(self.can('rwx', self.folder(0o300)), 1)

    def test_a_folder_above_that_keeps_it_out_fails(self) -> None:
        outer = self.folder(0o700)
        inner = outer / 'inner'
        inner.mkdir()
        outer.chmod(0o600)
        self.assertEqual(self.can('r', inner), 1)

    def test_a_missing_path_fails(self) -> None:
        self.assertEqual(self.can('r', self.top / 'missing'), 1)


class TestNoTestCommandAsAnotherUser(unittest.TestCase):
    def test_no_host_script_asks_test_as_another_user(self) -> None:
        for script in sorted(Path('deploy/host').glob('*.sh')):
            with self.subTest(script=script.name):
                self.assertNotRegex(
                    script.read_text(), r'runuser\b[^\n]*--\s+test\b'
                )


if __name__ == '__main__':
    unittest.main()
