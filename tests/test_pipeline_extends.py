"""A project file extends a shared base (``extends:``).

The agents, stages and image several projects share live in one base
file; each project keeps a small file that names it. Mappings merge key
by key, anything else replaces, a relative path resolves against the
file that wrote it, and every check runs on the merged document. Which
file may hold which setting is tested in ``test_pipeline_tiers``.

Run: .venv/bin/python -m unittest tests.test_pipeline_extends
"""

from __future__ import annotations

import unittest

from tests.support.pipeline_files import BASE, ExtendsTest

#: An ``image:`` the base starts, for the project to finish.
_IMAGE = {'from': 'omnigent-host:v1', 'cpus': 2}


class TestTheProjectGetsTheBase(ExtendsTest):
    def test_it_runs_the_bases_agents_and_stages(self) -> None:
        config = self.project()
        self.assertEqual(list(config.agents), ['build', 'sec'])
        self.assertEqual([s.id for s in config.stages], ['build', 'review'])
        self.assertEqual(config.turn_timeout, 1800)

    def test_its_name_is_the_project_files(self) -> None:
        self.assertEqual(self.project().name, 'pipeline')


class TestMergeRules(ExtendsTest):
    def test_a_mapping_merges_key_by_key(self) -> None:
        self.base(image=_IMAGE)
        image = self.project(image={'setup': 'make tools'}).image
        assert image is not None
        self.assertEqual(
            (image.base, image.cpus, image.setup),
            ('omnigent-host:v1', 2, 'make tools'),
        )

    def test_a_list_replaces_the_bases(self) -> None:
        self.write('shared/root.yaml', BASE)
        self.write('shared/base.yaml', {
            'extends': 'root.yaml',
            'stages': [{'id': 'only', 'run': 'build', 'write': True}],
        })
        self.assertEqual([s.id for s in self.project().stages], ['only'])

    def test_a_null_leaves_the_bases_value(self) -> None:
        self.write('shared/root.yaml', BASE)
        self.write('shared/base.yaml',
                   {'extends': 'root.yaml', 'turn_timeout': None})
        self.assertEqual(self.project().turn_timeout, 1800)


class TestPathsResolveAgainstTheirOwnFile(ExtendsTest):
    def test_a_bases_paths_are_read_from_the_bases_folder(self) -> None:
        (self.root / 'shared' / 'role.md').write_text('the role')
        self.base(agents={
            'build': {'prompt_file': 'role.md'},
            'sec': {'template': 'security-reviewer'},
        })
        self.assertEqual(self.project().agents['build'].prompt, 'the role')

    def test_a_projects_paths_are_read_from_its_own_folder(self) -> None:
        (self.root / 'proj' / 'brief.md').parent.mkdir(exist_ok=True)
        (self.root / 'proj' / 'brief.md').write_text('the brief')
        self.assertEqual(self.project(task_file='brief.md').task, 'the brief')


class TestTheBaseItNames(ExtendsTest):
    def test_an_absolute_path_is_used_as_written(self) -> None:
        base = str(self.root / 'shared' / 'base.yaml')
        config = self.project(extends=base)
        self.assertEqual(list(config.agents), ['build', 'sec'])


class TestChains(ExtendsTest):
    def test_a_base_may_extend_another(self) -> None:
        self.write('shared/root.yaml', {'prewarm': False, 'turn_timeout': 9})
        self.base(extends='root.yaml')
        config = self.project()
        self.assertFalse(config.prewarm)
        self.assertEqual(config.turn_timeout, 1800)

    def test_files_that_extend_each_other_are_refused(self) -> None:
        self.base(extends='../proj/pipeline.yaml')
        self.assertIn('in a circle', self.refused())


class TestRefusals(ExtendsTest):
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
        # The base sets an image and the project a gate image: neither
        # file alone has both, and together they are refused.
        self.base(image=_IMAGE)
        message = self.refused(
            image={'setup': 'make tools'},
            verify={'command': 'make test', 'image': 'other:v1'},
        )
        self.assertIn('verify.image and image: are both set', message)

    def test_a_refusal_says_which_files_were_merged(self) -> None:
        message = self.refused(on_blok='x')
        self.assertIn("unknown key(s) 'on_blok'", message)
        self.assertIn('after merging pipeline.yaml onto', message)
        self.assertIn('base.yaml', message)


if __name__ == '__main__':
    unittest.main()
