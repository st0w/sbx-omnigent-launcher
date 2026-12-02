"""The shared bases the launcher ships under ``pipelines/``.

Each is a live configuration that project files extend from the
deployed launcher, so a launcher change that stops one loading would
stop every project that extends it at its next start.

Run: .venv/bin/python -m unittest tests.test_shipped_bases
"""

from __future__ import annotations

import unittest
from pathlib import Path

from sbx_omnigent.pipeline.alone import check_base, check_project
from sbx_omnigent.pipeline.load import load_pipeline

_ROOT = Path(__file__).resolve().parent.parent
_BASES = _ROOT / 'pipelines'

#: The example of a project file that extends a shipped base.
_EXAMPLE = _ROOT / 'examples' / 'shared-base' / 'pipeline.yaml'


class TestShippedBases(unittest.TestCase):
    def test_there_is_one_to_check(self) -> None:
        self.assertIn('full-cadre.yaml', [p.name for p in _BASES.iterdir()])

    def test_each_loads_as_a_base(self) -> None:
        for path in sorted(_BASES.glob('*.yaml')):
            with self.subTest(base=path.name):
                config = check_base(path)
                self.assertTrue(config.agents)


class TestTheExampleProjectFile(unittest.TestCase):
    def test_it_holds_only_project_settings(self) -> None:
        check_project(_EXAMPLE)

    def test_it_loads_with_the_base_it_extends(self) -> None:
        config = load_pipeline(_EXAMPLE)
        self.assertIn('refactor', [stage.id for stage in config.stages])
        self.assertEqual(config.publish.mode, 'pr')


if __name__ == '__main__':
    unittest.main()
