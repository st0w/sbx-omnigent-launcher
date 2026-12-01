"""``omni-sbx-validate``: pipeline files, checked by the loader.

A whole pipeline is loaded as the runner loads it. A base, or a project
file, can be checked alone, so the repo each lives in can check it
without the other: held to its tier, with a stand-in for what the other
tier supplies.

Run: .venv/bin/python -m unittest tests.test_pipeline_validate_cli
"""

from __future__ import annotations

import unittest

from click.testing import CliRunner, Result

from sbx_omnigent.pipeline.cli import main
from tests.support.pipeline_files import BASE, ExtendsTest

#: A project file whose base is not on disk, as in its own repo's CI.
_PROJECT = {'extends': '../config/base.yaml', 'repo': './repo'}


class _CliTest(ExtendsTest):
    def run_cli(self, *args: str) -> Result:
        return CliRunner().invoke(main, list(args))

    def validate(self, tier: str, name: str, data: object) -> Result:
        """:returns: The result on *data*, written as *name*."""
        path = self.write(name, data)
        return self.run_cli('--tier', tier, str(path))


class TestAWholePipeline(_CliTest):
    def test_a_good_file_passes(self) -> None:
        result = self.validate('pipeline', 'p.yaml',
                               {**BASE, 'repo': './repo'})
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn('p.yaml: ok', result.stdout)

    def test_a_project_file_is_loaded_with_its_base(self) -> None:
        self.write('proj/pipeline.yaml',
                   {'extends': '../shared/base.yaml', 'repo': './repo'})
        result = self.run_cli(str(self.root / 'proj/pipeline.yaml'))
        self.assertEqual(result.exit_code, 0, result.output)

    def test_a_refusal_says_why_and_exits_1(self) -> None:
        result = self.validate('pipeline', 'p.yaml', {**BASE, 'repo': 7})
        self.assertEqual(result.exit_code, 1)
        self.assertIn('p.yaml: refused', result.stderr)
        self.assertIn('repo must be a non-empty string', result.stderr)

    def test_every_file_is_checked_and_any_refusal_fails(self) -> None:
        good = self.write('good.yaml', {**BASE, 'repo': './repo'})
        bad = self.write('bad.yaml', {**BASE, 'repo': './repo', 'x': 1})
        result = self.run_cli(str(bad), str(good))
        self.assertEqual(result.exit_code, 1)
        self.assertIn('good.yaml: ok', result.stdout)
        self.assertIn('bad.yaml: refused', result.stderr)

    def test_a_missing_file_is_refused(self) -> None:
        result = self.run_cli(str(self.root / 'nope.yaml'))
        self.assertEqual(result.exit_code, 1)
        self.assertIn('cannot read pipeline file', result.stderr)


class TestABaseAlone(_CliTest):
    def test_a_base_passes_without_a_project(self) -> None:
        result = self.validate('base', 'b.yaml', {
            **BASE, 'image': {'from': 'omnigent-host:v1'},
            'publish': {'branch': 'review'},
        })
        self.assertEqual(result.exit_code, 0, result.output)

    def test_a_project_setting_is_refused(self) -> None:
        result = self.validate('base', 'b.yaml', {**BASE, 'egress': ['x']})
        self.assertEqual(result.exit_code, 1)
        self.assertIn('a base cannot set egress.', result.stderr)

    def test_the_loaders_checks_run(self) -> None:
        stages = [{'id': 'build', 'run': 'nobody', 'write': True}]
        result = self.validate('base', 'b.yaml', {**BASE, 'stages': stages})
        self.assertEqual(result.exit_code, 1)
        self.assertIn('nobody', result.stderr)

    def test_the_bases_it_extends_are_held_to_the_base_tier(self) -> None:
        self.write('root.yaml', {'repo': './repo'})
        result = self.validate('base', 'b.yaml',
                               {**BASE, 'extends': 'root.yaml'})
        self.assertEqual(result.exit_code, 1)
        self.assertIn('root.yaml: a base cannot set repo.', result.stderr)


class TestAProjectFileAlone(_CliTest):
    def test_it_passes_without_reading_its_base(self) -> None:
        result = self.validate('project', 'proj/pipeline.yaml', {
            **_PROJECT, 'image': {'setup': 'make tools'},
            'verify': {'command': 'make test'}, 'publish': 'pr',
        })
        self.assertEqual(result.exit_code, 0, result.output)

    def test_a_base_setting_is_refused(self) -> None:
        result = self.validate('project', 'proj/pipeline.yaml',
                               {**_PROJECT, 'turn_timeout': 5})
        self.assertEqual(result.exit_code, 1)
        self.assertIn('cannot set turn_timeout.', result.stderr)

    def test_the_loaders_checks_run(self) -> None:
        result = self.validate('project', 'proj/pipeline.yaml', {
            **_PROJECT, 'verify': {'command': 'make', 'cpus': 0},
        })
        self.assertEqual(result.exit_code, 1)
        self.assertIn('verify.cpus', result.stderr)

    def test_a_file_that_extends_nothing_is_refused(self) -> None:
        result = self.validate('project', 'p.yaml', {'repo': './repo'})
        self.assertEqual(result.exit_code, 1)
        self.assertIn('names its base with extends:', result.stderr)


class TestWhatSpansBothFiles(_CliTest):
    def test_is_refused_only_when_loaded_whole(self) -> None:
        self.base(image={'from': 'omnigent-host:v1'})
        # The base starts an image the project never finishes.
        path = str(self.write('proj/pipeline.yaml', {
            'extends': '../shared/base.yaml', 'repo': './repo',
        }))
        self.assertEqual(
            self.run_cli('--tier', 'project', path).exit_code, 0
        )
        whole = self.run_cli(path)
        self.assertEqual(whole.exit_code, 1)
        self.assertIn('image.setup is required', whole.stderr)


class TestUsage(_CliTest):
    def test_no_files_is_a_usage_error(self) -> None:
        self.assertEqual(self.run_cli().exit_code, 2)

    def test_an_unknown_tier_is_a_usage_error(self) -> None:
        path = self.write('p.yaml', {**BASE, 'repo': './repo'})
        self.assertEqual(
            self.run_cli('--tier', 'host', str(path)).exit_code, 2
        )


if __name__ == '__main__':
    unittest.main()
