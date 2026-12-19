"""
``deploy/host/setup-campaign.sh``: what it refuses before it changes
anything.

It installs a unit and a polkit rule, so it is only ever run here as a
user who is not root. Run from the repository root.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

_SETUP = Path('deploy/host/setup-campaign.sh')


@unittest.skipIf(os.geteuid() == 0, 'never run the setup as root here')
class TestSetupCampaignRefuses(unittest.TestCase):
    def setup(self, *args: str) -> subprocess.CompletedProcess[str]:
        """:returns: The setup, run with *args*."""
        return subprocess.run(
            ['/bin/bash', str(_SETUP), *args],
            capture_output=True, text=True, check=False, timeout=60,
        )

    def refused(
        self, result: subprocess.CompletedProcess[str], words: str
    ) -> None:
        """Assert *result* was refused with *words* and nothing else."""
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertEqual(result.stdout, '')
        self.assertIn(words, result.stderr)

    def test_the_wrong_number_of_arguments(self) -> None:
        for args in ((), ('demo',), ('demo', '/opt/launcher', 'extra')):
            with self.subTest(args=args):
                self.refused(self.setup(*args), 'usage')

    def test_a_project_name_setup_runner_would_refuse(self) -> None:
        for project in (
            '', 'Demo', '-demo', 'demo-', 'de mo', 'demo/x', 'a' * 29,
            'demo.x',
        ):
            with self.subTest(project=project):
                self.refused(
                    self.setup(project, '/opt/launcher'), 'project must'
                )

    def test_a_launcher_path_the_unit_could_not_hold_as_it_is(
        self,
    ) -> None:
        for launcher in (
            'opt/launcher', '', '/opt/my launcher', '/opt/a#b',
            '/opt/a&b', '/opt/a%i', '/opt/a\nb', "/opt/a'b",
        ):
            with self.subTest(launcher=launcher):
                self.refused(
                    self.setup('demo', launcher), 'launcher must be an'
                )

    def test_a_launcher_path_that_is_not_its_real_path(self) -> None:
        with tempfile.TemporaryDirectory() as top:
            real = Path(top).resolve() / 'launcher'
            real.mkdir()
            link = Path(top).resolve() / 'link'
            link.symlink_to(real)
            for path in (str(link), f'{real}/', f'{real}/../launcher'):
                with self.subTest(path=path):
                    self.refused(self.setup('demo', path), 'real path')

    def test_anyone_but_root(self) -> None:
        self.refused(self.setup('demo', '/opt/launcher'), 'run as root')


if __name__ == '__main__':
    unittest.main()
