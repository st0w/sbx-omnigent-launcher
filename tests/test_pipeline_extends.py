"""A project file extends a shared base (``extends:``).

The agents, stages and image several projects share live in one base
file; each project keeps a small file that names it. Mappings merge key
by key, anything else replaces, a relative path resolves against the
file that wrote it, and every check runs on the merged document.

Run: .venv/bin/python -m unittest tests.test_pipeline_extends
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import yaml

from sbx_omnigent.pipeline.errors import PipelineError
from sbx_omnigent.pipeline.load import load_pipeline
from sbx_omnigent.pipeline.model import PipelineConfig

#: A base: two agents and the stages between them, no project.
_BASE = {
    'version': 1,
    'agents': {
        'build': {'template': 'coder', 'model': 'claude-sonnet-5',
                  'effort': 'high'},
        'sec': {'template': 'security-reviewer'},
    },
    'stages': [
        {'id': 'build', 'run': 'build', 'write': True},
        {'id': 'review', 'run': 'sec', 'needs': 'build',
         'gate': 'consensus', 'on_block': 'build'},
    ],
    'turn_timeout': 1800,
    'disk': {'per_vm_gb': 3.5, 'per_worktree_gb': 4.0},
}


class _ExtendsTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.write('shared/base.yaml', _BASE)

    def write(self, name: str, data: object) -> Path:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(yaml.safe_dump(data), encoding='utf-8')
        return path

    def project(self, **keys: object) -> PipelineConfig:
        """Load ``proj/pipeline.yaml``: the base, plus *keys*."""
        return load_pipeline(self.write('proj/pipeline.yaml', {
            'extends': '../shared/base.yaml', 'repo': './repo', **keys,
        }))

    def refused(self, **keys: object) -> str:
        with self.assertRaises(PipelineError) as caught:
            self.project(**keys)
        return str(caught.exception)


class TestTheProjectGetsTheBase(_ExtendsTest):
    def test_it_runs_the_bases_agents_and_stages(self) -> None:
        config = self.project()
        self.assertEqual(list(config.agents), ['build', 'sec'])
        self.assertEqual([s.id for s in config.stages], ['build', 'review'])
        self.assertEqual(config.turn_timeout, 1800)

    def test_its_name_is_the_project_files(self) -> None:
        self.assertEqual(self.project().name, 'pipeline')


class TestMergeRules(_ExtendsTest):
    def test_a_mapping_merges_key_by_key(self) -> None:
        config = self.project(agents={'build': {'model': 'claude-opus-5'}})
        self.assertEqual(config.agents['build'].model, 'claude-opus-5')
        self.assertEqual(config.agents['build'].effort, 'high')
        self.assertIn('sec', config.agents)

    def test_a_nested_block_merges_too(self) -> None:
        config = self.project(disk={'per_vm_gb': 6})
        self.assertEqual(
            (config.disk.per_vm_gb, config.disk.per_worktree_gb), (6.0, 4.0)
        )

    def test_a_list_replaces_the_bases(self) -> None:
        config = self.project(stages=[{'id': 'only', 'run': 'build',
                                       'write': True}])
        self.assertEqual([s.id for s in config.stages], ['only'])

    def test_a_value_replaces_the_bases(self) -> None:
        self.assertEqual(self.project(turn_timeout=60).turn_timeout, 60)

    def test_a_null_leaves_the_bases_value(self) -> None:
        self.assertEqual(self.project(turn_timeout=None).turn_timeout, 1800)


class TestPathsResolveAgainstTheirOwnFile(_ExtendsTest):
    def test_a_bases_paths_are_read_from_the_bases_folder(self) -> None:
        (self.root / 'shared' / 'ctx.md').write_text('shared context')
        (self.root / 'shared' / 'role.md').write_text('the role')
        self.write('shared/base.yaml', {
            **_BASE,
            'context_file': 'ctx.md',
            'agents': {
                'build': {'prompt_file': 'role.md'},
                'sec': {'template': 'security-reviewer'},
            },
        })
        config = self.project()
        self.assertEqual(config.context, 'shared context')
        self.assertEqual(config.agents['build'].prompt, 'the role')

    def test_a_projects_paths_are_read_from_its_own_folder(self) -> None:
        (self.root / 'proj' / 'brief.md').parent.mkdir(exist_ok=True)
        (self.root / 'proj' / 'brief.md').write_text('the brief')
        self.assertEqual(self.project(task_file='brief.md').task, 'the brief')


class TestChains(_ExtendsTest):
    def test_a_base_may_extend_another(self) -> None:
        self.write('shared/root.yaml', {'prewarm': False, 'turn_timeout': 9})
        self.write('shared/base.yaml', {**_BASE, 'extends': 'root.yaml'})
        config = self.project()
        self.assertFalse(config.prewarm)
        self.assertEqual(config.turn_timeout, 1800)

    def test_files_that_extend_each_other_are_refused(self) -> None:
        self.write('shared/base.yaml',
                   {**_BASE, 'extends': '../proj/pipeline.yaml'})
        self.assertIn('in a circle', self.refused())


class TestRefusals(_ExtendsTest):
    def test_a_missing_base_is_named(self) -> None:
        self.assertIn(
            'nope.yaml', self.refused(extends='../shared/nope.yaml')
        )

    def test_extends_must_be_a_path(self) -> None:
        self.assertIn(
            'extends must be the path of the base file',
            self.refused(extends=['../shared/base.yaml']),
        )

    def test_a_base_that_is_not_a_mapping_is_refused(self) -> None:
        self.write('shared/base.yaml', ['not', 'a', 'mapping'])
        self.assertIn('must be a mapping', self.refused())

    def test_the_checks_run_on_the_merged_document(self) -> None:
        # The project names an agent only the base declares, and the
        # base alone has no repo: neither file loads alone, both do
        # together.
        config = self.project(stages=[{'id': 's', 'run': 'sec'}])
        self.assertEqual(config.stages[0].run, ('sec',))

    def test_a_refusal_says_which_files_were_merged(self) -> None:
        message = self.refused(on_blok='x')
        self.assertIn("unknown key(s) 'on_blok'", message)
        self.assertIn('after merging pipeline.yaml onto', message)
        self.assertIn('base.yaml', message)


if __name__ == '__main__':
    unittest.main()
