"""
The scripts that guard taking access off a checkout.

``check-path-unused.sh`` changes nothing, so it runs here for real,
with a folder of units of the test's own. ``drop-checkout-reader.sh``
changes access, so it is only ever run here as a user who is not root:
these tests cover what it refuses before it would change anything. Run
from the repository root.
"""

from __future__ import annotations

import os
import pwd
import subprocess
import tempfile
import unittest
from pathlib import Path

_CHECK = Path('deploy/host/check-path-unused.sh')
_DROP = Path('deploy/host/drop-checkout-reader.sh')
_ME = pwd.getpwuid(os.geteuid()).pw_name


def _run(
    *argv: str, cwd: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        list(argv), capture_output=True, text=True, check=False,
        timeout=60, cwd=cwd,
    )


class _Folder(unittest.TestCase):
    """A real folder to check, and an empty folder of units."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.top = Path(tmp.name).resolve()
        self.path = self.top / 'example'
        (self.path / '.git').mkdir(parents=True)
        self.units = self.top / 'units'
        self.units.mkdir()

    def check(self, *argv: str) -> subprocess.CompletedProcess[str]:
        return _run(
            '/bin/bash', str(_CHECK.resolve()),
            '--unit-dir', str(self.units), *argv,
        )

    def unit(self, text: str, name: str = 'probe.service') -> None:
        (self.units / name).write_text(f'[Service]\n{text}\n')

    def work_inside(self) -> int:
        """A process of this user, working in the folder; its pid."""
        sleeper = subprocess.Popen(['sleep', '60'], cwd=self.path)
        self.addCleanup(sleeper.wait, 5)
        self.addCleanup(sleeper.kill)
        return sleeper.pid


class TestCheckPathUnusedRefusesItsArguments(_Folder):
    def refused(self, result: subprocess.CompletedProcess[str]) -> str:
        self.assertEqual(result.returncode, 2, result.stdout)
        return result.stderr

    def test_no_path(self) -> None:
        self.assertIn('usage:', self.refused(self.check()))

    def test_two_paths(self) -> None:
        result = self.check(str(self.path), str(self.top))
        self.assertIn('usage:', self.refused(result))

    def test_an_option_it_does_not_know(self) -> None:
        result = self.check('--all', str(self.path))
        self.assertIn("no option '--all'", self.refused(result))

    def test_an_option_without_its_value(self) -> None:
        result = _run('/bin/bash', str(_CHECK), '--only')
        self.assertIn('needs a value', self.refused(result))

    def test_a_relative_path(self) -> None:
        self.assertIn('absolute', self.refused(self.check('example')))

    def test_a_path_through_a_link(self) -> None:
        link = self.top / 'link'
        link.symlink_to(self.path)
        for path in (str(link), f'{self.path}/', f'{self.top}/x/../example'):
            with self.subTest(path=path):
                self.assertIn('real path', self.refused(self.check(path)))

    def test_the_root_folder(self) -> None:
        self.assertIn('cannot be /', self.refused(self.check('/')))

    def test_both_only_and_except(self) -> None:
        result = self.check('--only', _ME, '--except', _ME, str(self.path))
        self.assertIn('not both', self.refused(result))

    def test_a_user_that_does_not_exist(self) -> None:
        for option in ('--only', '--except'):
            with self.subTest(option=option):
                result = self.check(option, 'no-such-user-x', str(self.path))
                self.assertIn('no user', self.refused(result))


class TestCheckPathUnusedFindsUnits(_Folder):
    def test_a_folder_nothing_uses_passes(self) -> None:
        result = self.check(str(self.path))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('unused', result.stdout)

    def test_a_unit_working_in_it_is_refused(self) -> None:
        self.unit(f'WorkingDirectory={self.path}')
        result = self.check(str(self.path))
        self.assertEqual(result.returncode, 1)
        self.assertIn('probe.service', result.stderr)

    def test_a_unit_naming_a_path_inside_it_is_refused(self) -> None:
        for text in (
            f'EnvironmentFile=-{self.path}/run.env',
            f'ExecStart=/bin/sh "{self.path}/run.sh"',
            f'ReadWritePaths={self.path}',
        ):
            with self.subTest(text=text):
                self.unit(text)
                self.assertEqual(self.check(str(self.path)).returncode, 1)

    def test_a_drop_in_is_searched(self) -> None:
        drop_ins = self.units / 'probe.service.d'
        drop_ins.mkdir()
        (drop_ins / 'here.conf').write_text(
            f'[Service]\nWorkingDirectory={self.path}\n'
        )
        self.assertEqual(self.check(str(self.path)).returncode, 1)

    def test_a_unit_run_as_a_user_who_keeps_access_is_refused(self) -> None:
        self.unit(f'User={_ME}\nWorkingDirectory={self.path}')
        result = self.check('--except', _ME, str(self.path))
        self.assertEqual(result.returncode, 1)

    def test_a_longer_name_beside_it_passes(self) -> None:
        for text in (
            f'WorkingDirectory={self.path}-old',
            f'WorkingDirectory={self.path}.bak',
            f'WorkingDirectory=/x{self.path}',
        ):
            with self.subTest(text=text):
                self.unit(text)
                result = self.check(str(self.path))
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_its_folder_above_passes(self) -> None:
        self.unit(f'WorkingDirectory={self.top}')
        self.assertEqual(self.check(str(self.path)).returncode, 0)


class TestCheckPathUnusedFindsProcesses(_Folder):
    def test_a_process_working_in_it_is_refused(self) -> None:
        pid = self.work_inside()
        result = self.check(str(self.path))
        self.assertEqual(result.returncode, 1)
        self.assertIn(f'{pid} {_ME} cwd={self.path}', result.stderr)

    def test_a_process_of_a_counted_user_is_refused(self) -> None:
        self.work_inside()
        result = self.check('--only', _ME, str(self.path))
        self.assertEqual(result.returncode, 1)

    def test_a_process_of_a_user_not_counted_passes(self) -> None:
        self.work_inside()
        for option in ('--except', '--only'):
            user = _ME if option == '--except' else 'nobody'
            with self.subTest(option=option):
                result = self.check(option, user, str(self.path))
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_process_in_a_folder_inside_it_is_refused(self) -> None:
        inner = self.path / 'src'
        inner.mkdir()
        sleeper = subprocess.Popen(['sleep', '60'], cwd=inner)
        self.addCleanup(sleeper.wait, 5)
        self.addCleanup(sleeper.kill)
        self.assertEqual(self.check(str(self.path)).returncode, 1)

    def test_its_own_process_is_not_counted(self) -> None:
        result = _run(
            '/bin/bash', str(_CHECK.resolve()),
            '--unit-dir', str(self.units), str(self.path), cwd=self.path,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    @unittest.skipIf(os.geteuid() == 0, 'checks what a user sees')
    def test_anyone_but_root_is_told_what_they_cannot_see(self) -> None:
        result = self.check(str(self.path))
        self.assertIn('not root', result.stderr)


@unittest.skipIf(os.geteuid() == 0, 'never change access as root here')
class TestDropCheckoutReaderRefuses(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.top = Path(tmp.name).resolve()
        self.checkout = self.top / 'example'
        (self.checkout / '.git').mkdir(parents=True)

    def drop(
        self, checkout: str | None = None, reader: str = 'nobody',
    ) -> subprocess.CompletedProcess[str]:
        where = str(self.checkout) if checkout is None else checkout
        return _run('/bin/bash', str(_DROP), where, reader)

    def refused(self, result: subprocess.CompletedProcess[str]) -> str:
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertEqual(result.stdout, '')
        return result.stderr

    def test_the_wrong_number_of_arguments(self) -> None:
        for argv in ((), ('/x',), ('/x', 'nobody', 'extra')):
            with self.subTest(argv=argv):
                result = _run('/bin/bash', str(_DROP), *argv)
                self.assertIn('usage:', self.refused(result))

    def test_a_relative_checkout(self) -> None:
        self.assertIn('absolute', self.refused(self.drop('example')))

    def test_a_checkout_through_a_link(self) -> None:
        link = self.top / 'link'
        link.symlink_to(self.checkout)
        self.assertIn('real path', self.refused(self.drop(str(link))))

    def test_the_root_folder(self) -> None:
        self.assertIn('cannot be /', self.refused(self.drop('/')))

    def test_a_folder_that_is_not_a_checkout(self) -> None:
        for path, said in (
            (self.top / 'missing', 'not a directory'),
            (self.top, 'not a git checkout'),
        ):
            with self.subTest(path=path):
                result = self.drop(str(path))
                self.assertIn(said, self.refused(result))

    def test_anyone_but_root(self) -> None:
        self.assertIn('run as root', self.refused(self.drop()))


if __name__ == '__main__':
    unittest.main()
