"""``omni-sbx-validate`` where Omnigent is not installed.

Omnigent is not published, so a project repo's pre-commit hook and CI
check its pipeline file without it. A project file holds no agents and
needs nothing from Omnigent. A file whose agents do need its rules is
refused there, never passed with the check skipped.

Each case runs in a fresh interpreter in which importing Omnigent
fails, as it does where it is not installed.

Run: .venv/bin/python -m unittest tests.test_validate_without_omnigent
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

#: Runs the command with every import of Omnigent failing.
_WITHOUT_OMNIGENT = '''
import sys
from importlib.abc import MetaPathFinder

class NoOmnigent(MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if name == 'omnigent' or name.startswith('omnigent.'):
            raise ModuleNotFoundError(f'No module named {name!r}')
        return None

sys.meta_path.insert(0, NoOmnigent())
from sbx_omnigent.pipeline.cli import main
main()
'''

_BASE = {
    'agents': {'build': {'template': 'coder'}},
    'stages': [{'id': 'build', 'run': 'build', 'write': True}],
}


class TestWithoutOmnigent(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def write(self, name: str, data: object) -> str:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(yaml.safe_dump(data), encoding='utf-8')
        return str(path)

    def validate(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, '-c', _WITHOUT_OMNIGENT, *args],
            capture_output=True, text=True, check=False, timeout=120,
        )

    def test_omnigent_really_is_missing(self) -> None:
        result = subprocess.run(
            [sys.executable, '-c',
             _WITHOUT_OMNIGENT.replace(
                 'from sbx_omnigent.pipeline.cli import main\nmain()',
                 'import omnigent',
             )],
            capture_output=True, text=True, check=False, timeout=120,
        )
        self.assertIn('ModuleNotFoundError', result.stderr)

    def test_a_project_file_is_checked(self) -> None:
        path = self.write('proj/pipeline.yaml', {
            'extends': '../base.yaml', 'repo': './repo', 'publish': 'pr',
        })
        result = self.validate('--tier', 'project', path)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('ok', result.stdout)

    def test_a_project_file_is_still_held_to_its_tier(self) -> None:
        path = self.write('proj/pipeline.yaml', {
            'extends': '../base.yaml', 'repo': './repo', 'turn_timeout': 5,
        })
        result = self.validate('--tier', 'project', path)
        self.assertEqual(result.returncode, 1)
        self.assertIn('cannot set turn_timeout', result.stderr)

    def test_agents_that_pin_nothing_are_checked(self) -> None:
        result = self.validate('--tier', 'base', self.write('b.yaml', _BASE))
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_a_pinned_model_is_refused_not_skipped(self) -> None:
        base = {**_BASE, 'agents': {
            'build': {'template': 'coder', 'model': 'claude-opus-5'},
        }}
        result = self.validate('--tier', 'base', self.write('b.yaml', base))
        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "agent 'build': checking its model 'claude-opus-5' needs "
            'Omnigent', result.stderr,
        )

    def test_a_codex_effort_is_refused_not_skipped(self) -> None:
        base = {**_BASE, 'agents': {'build': {
            'template': 'coder', 'harness': 'codex-native',
            'effort': 'high',
        }}}
        result = self.validate('--tier', 'base', self.write('b.yaml', base))
        self.assertEqual(result.returncode, 1)
        self.assertIn("checking its effort 'high' needs Omnigent",
                      result.stderr)


if __name__ == '__main__':
    unittest.main()
