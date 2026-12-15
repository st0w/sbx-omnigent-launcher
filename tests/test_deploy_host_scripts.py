"""The host setup scripts under ``deploy/host`` and their unit check.

``setup-runner.sh`` makes users and changes folder owners, so it is
only ever run here as a user who is not root: these tests cover what it
refuses before it would change anything. ``check-units.sh`` runs
systemd's own check of a unit file. Run from the repository root.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

_SETUP = Path('deploy/host/setup-runner.sh')
_AGENT = Path('deploy/host/setup-agent-account.sh')
_CHECK = Path('scripts/check-units.sh')
_HOST = Path('deploy/host/omnigent-agent-host@.service')
_UNITS = sorted(
    unit for unit in Path('deploy/host').iterdir()
    if unit.suffix in ('.service', '.socket')
)


def _run(*argv: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        list(argv), capture_output=True, text=True, check=False, timeout=60
    )


def _wanted_by(unit: Path) -> set[str]:
    """
    The units that start *unit* once it is enabled.

    :param unit: A unit file.
    :returns: Each name in its ``[Install]`` section's ``WantedBy=``.
    """
    section = ''
    wanted: set[str] = set()
    for raw in unit.read_text().splitlines():
        line = raw.strip()
        if line.startswith('['):
            section = line
        elif section == '[Install]' and line.startswith('WantedBy='):
            wanted.update(line.removeprefix('WantedBy=').split())
    return wanted


@unittest.skipIf(os.geteuid() == 0, 'never run the setup as root here')
class TestSetupRunnerRefuses(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.top = Path(tmp.name).resolve()
        self.worktrees = self.top / 'worktrees'
        self.worktrees.mkdir()

    def setup(
        self, project: str = 'demo', run_root: str | None = None,
        worktree_root: str | None = None, user: str = 'nobody',
    ) -> subprocess.CompletedProcess[str]:
        return _run(
            '/bin/bash', str(_SETUP), project,
            run_root or str(self.top / 'runs-demo'),
            worktree_root or str(self.worktrees), user,
        )

    def refused(self, result: subprocess.CompletedProcess[str]) -> str:
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertEqual(result.stdout, '')
        return result.stderr

    def test_the_wrong_number_of_arguments(self) -> None:
        for argv in ((), ('demo',), ('a', 'b', 'c', 'd', 'e')):
            with self.subTest(argv=argv):
                result = _run('/bin/bash', str(_SETUP), *argv)
                self.assertIn('usage:', self.refused(result))

    def test_a_project_name_the_service_would_refuse(self) -> None:
        for project in (
            '', 'Demo', 'de mo', '-demo', 'demo-', 'de/mo', 'de_mo',
            'a' * 29, '../x',
        ):
            with self.subTest(project=project):
                self.assertIn(
                    'project must be', self.refused(self.setup(project))
                )

    def test_a_project_name_of_28_characters_passes_its_check(self) -> None:
        self.assertIn('run as root', self.refused(self.setup('a' * 28)))

    def test_a_relative_path(self) -> None:
        for name, kwargs in (
            ('run-root', {'run_root': 'runs/demo'}),
            ('worktree-root', {'worktree_root': 'worktrees'}),
        ):
            with self.subTest(name=name):
                self.assertIn(
                    f'{name} must be an absolute path',
                    self.refused(self.setup(**kwargs)),
                )

    def test_a_path_that_is_not_its_real_path(self) -> None:
        link = self.top / 'link'
        link.symlink_to(self.top)
        for path in (
            f'{link}/runs-demo', f'{self.top}/x/../runs-demo',
            f'{self.top}//runs-demo', f'{self.top}/runs-demo/',
        ):
            with self.subTest(path=path):
                self.assertIn(
                    'real path', self.refused(self.setup(run_root=path))
                )

    def test_a_run_root_holding_the_worktree_root(self) -> None:
        for run_root in (str(self.worktrees), str(self.top), '/'):
            with self.subTest(run_root=run_root):
                self.assertIn(
                    'holds the worktree root',
                    self.refused(self.setup(run_root=run_root)),
                )

    def test_a_run_root_in_the_vm_budget(self) -> None:
        budget = self.worktrees / '.sbx-omnigent-vms'
        for run_root in (budget, budget / 'demo'):
            with self.subTest(run_root=run_root):
                self.assertIn(
                    'inside the VM budget',
                    self.refused(self.setup(run_root=str(run_root))),
                )

    def test_a_run_root_beside_a_similar_name_passes_its_check(self) -> None:
        # Only a folder under the worktree root counts as inside it.
        sibling = f'{self.worktrees}-demo'
        result = self.setup(run_root=sibling)
        self.assertIn('run as root', self.refused(result))

    def test_a_name_the_worktree_root_starts_with_passes_its_check(
        self,
    ) -> None:
        # Its name is the start of the worktree root's, but it does not
        # hold it.
        result = self.setup(run_root=str(self.top / 'work'))
        self.assertIn('run as root', self.refused(result))

    def test_a_run_root_inside_the_worktree_root_passes_its_check(
        self,
    ) -> None:
        inside = str(self.worktrees / 'runs' / 'demo')
        self.assertIn('run as root', self.refused(self.setup(run_root=inside)))

    def test_anyone_but_root(self) -> None:
        self.assertIn('run as root', self.refused(self.setup()))


@unittest.skipIf(os.geteuid() == 0, 'never run the setup as root here')
class TestSetupAgentAccountRefuses(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.top = Path(tmp.name).resolve()
        self.checkout = self.top / 'example'
        (self.checkout / '.git').mkdir(parents=True)

    def setup(
        self, *argv: str, project: str = 'example',
        checkout: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        where = str(self.checkout) if checkout is None else checkout
        return _run(
            '/bin/bash', str(_AGENT), project, where, 'nobody', *argv
        )

    def refused(self, result: subprocess.CompletedProcess[str]) -> str:
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertEqual(result.stdout, '')
        return result.stderr

    def test_the_wrong_number_of_arguments(self) -> None:
        for argv in ((), ('example', '/x'), ('a', '/b', 'c', 'd', 'e')):
            with self.subTest(argv=argv):
                result = _run('/bin/bash', str(_AGENT), *argv)
                self.assertIn('usage:', self.refused(result))

    def test_a_bad_project_name(self) -> None:
        for project in ('', 'Example', '1example', 'ex_ample', 'a' * 25):
            with self.subTest(project=project):
                result = self.setup(project=project)
                self.assertIn('project must be', self.refused(result))

    def test_a_relative_checkout(self) -> None:
        result = self.setup(checkout='example')
        self.assertIn('absolute path', self.refused(result))

    def test_a_checkout_through_a_link(self) -> None:
        link = self.top / 'link'
        link.symlink_to(self.checkout)
        for path in (
            str(link), f'{self.top}/x/../example', f'{self.checkout}/',
        ):
            with self.subTest(path=path):
                result = self.setup(checkout=path)
                self.assertIn('real path', self.refused(result))

    def test_the_root_folder(self) -> None:
        self.assertIn('cannot be /', self.refused(self.setup(checkout='/')))

    def test_a_folder_that_is_not_a_checkout(self) -> None:
        for path, said in (
            (self.top / 'missing', 'not a directory'),
            (self.top, 'not a git checkout'),
        ):
            with self.subTest(path=path):
                result = self.setup(checkout=str(path))
                self.assertIn(said, self.refused(result))

    def test_anyone_but_root(self) -> None:
        for argv in ((), ('run-example',)):
            with self.subTest(argv=argv):
                self.assertIn(
                    'run as root', self.refused(self.setup(*argv))
                )


@unittest.skipUnless(
    shutil.which('systemd-analyze'), 'systemd-analyze is not installed'
)
class TestCheckUnits(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.top = Path(tmp.name)

    def unit(self, service: str, name: str = 'probe.service') -> str:
        path = self.top / name
        path.write_text(f'[Unit]\nDescription=probe\n\n[Service]\n{service}')
        return str(path)

    def test_the_units_in_this_repository_pass(self) -> None:
        self.assertTrue(_UNITS)
        result = _run(str(_CHECK), *map(str, _UNITS))
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_program_to_be_linked_under_usr_local_bin_passes(self) -> None:
        unit = self.unit('ExecStart=/usr/local/bin/not-installed-probe\n')
        result = _run(str(_CHECK), unit)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_program_under_the_install_placeholder_passes(self) -> None:
        unit = self.unit('ExecStart=/path/to/venv/bin/python -P -m x\n')
        result = _run(str(_CHECK), unit)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_placeholder_must_start_the_path(self) -> None:
        unit = self.unit('ExecStart=/opt/path/to/venv/bin/python\n')
        self.assertEqual(_run(str(_CHECK), unit).returncode, 1)

    def test_a_missing_program_anywhere_else_fails(self) -> None:
        unit = self.unit('ExecStart=/usr/local/lib/not-installed-probe\n')
        result = _run(str(_CHECK), unit)
        self.assertEqual(result.returncode, 1)
        self.assertIn('not-installed-probe', result.stderr)

    def test_a_missing_program_below_usr_local_bin_fails(self) -> None:
        unit = self.unit('ExecStart=/usr/local/bin/sub/not-installed-probe\n')
        self.assertEqual(_run(str(_CHECK), unit).returncode, 1)

    def test_a_warning_that_verify_lets_pass_fails(self) -> None:
        unit = self.unit('ExecStart=/bin/true\nNoSuchKey=1\n')
        result = _run(str(_CHECK), unit)
        self.assertEqual(result.returncode, 1)
        self.assertIn('NoSuchKey', result.stderr)

    def test_a_template_is_checked_too(self) -> None:
        unit = self.unit('ExecStart=/bin/true\nNoSuchKey=1\n', 'p@.service')
        self.assertEqual(_run(str(_CHECK), unit).returncode, 1)

    def test_no_files_passes(self) -> None:
        self.assertEqual(_run(str(_CHECK)).returncode, 0)


class TestTheAgentHostUnit(unittest.TestCase):
    """
    A host that gave up comes back when the server does.

    Omnigent's host exits 0 after the server refused it for about five
    minutes, so ``Restart=on-failure`` leaves it stopped: on 2026-12-14
    every host stayed down after a server outage until started by hand.
    """

    def test_a_server_start_starts_it(self) -> None:
        self.assertIn('omnigent-server.service', _wanted_by(_HOST))

    def test_the_boot_starts_it(self) -> None:
        self.assertIn('multi-user.target', _wanted_by(_HOST))

    def test_a_section_other_than_install_is_not_read(self) -> None:
        with tempfile.TemporaryDirectory() as top:
            unit = Path(top, 'probe.service')
            unit.write_text('[Unit]\nWantedBy=a.target\n')
            self.assertEqual(_wanted_by(unit), set())


if __name__ == '__main__':
    unittest.main()
