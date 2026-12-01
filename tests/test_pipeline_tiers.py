"""Each file holds only its own tier's settings.

A base, shared by several projects, holds the pipeline's shape; a
project file that extends it holds what is the project's own. Each file
is checked before the merge, a setting in the wrong file is refused
with the file and the setting named, and a setting no tier names is
refused in both.

Run: .venv/bin/python -m unittest tests.test_pipeline_tiers
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from sbx_omnigent.pipeline import tiers
from sbx_omnigent.pipeline.load import load_pipeline
from tests.support.pipeline_files import BASE, ExtendsTest

#: The image a base starts; the project adds its setup.
_IMAGE = {'from': 'omnigent-host:v1'}


def _keys(tier: tiers.Tier) -> set[str]:
    """:returns: Every setting *tier* may hold, as ``block.key``."""
    return set(tier.keys) | {
        f'{block}.{key}'
        for block, keys in tier.blocks.items() for key in keys
    }


def _every_setting() -> set[str]:
    """:returns: Every setting a pipeline file takes."""
    return (tiers.KNOWN - set(tiers.SPLIT)) | {
        f'{block}.{key}'
        for block, keys in tiers.SPLIT.items() for key in keys
    }


class TestTheListsAreComplete(unittest.TestCase):
    def test_every_setting_is_placed_in_a_tier(self) -> None:
        self.assertEqual(_keys(tiers.BASE) | _keys(tiers.PROJECT),
                         _every_setting())

    def test_only_version_and_extends_are_in_both(self) -> None:
        self.assertEqual(_keys(tiers.BASE) & _keys(tiers.PROJECT),
                         {'version', 'extends'})

    def test_an_unplaced_setting_is_refused_in_both_tiers(self) -> None:
        unplaced = {'generated': ['*.lock']}
        bare = tiers.Tier(keys=frozenset(), blocks={'image': frozenset(),
                          'publish': frozenset()}, refusal='')
        self.assertEqual(tiers.misplaced(unplaced, bare), ['generated'])


class TestTheProjectFile(ExtendsTest):
    def test_each_base_setting_is_refused(self) -> None:
        only_base = _keys(tiers.BASE) - _keys(tiers.PROJECT)
        for setting in sorted(only_base):
            block, _, key = setting.partition('.')
            value = {key: 'x'} if key else 'x'
            with self.subTest(setting=setting):
                message = self.refused(**{block: value})
                self.assertIn(f'cannot set {setting}.', message)
                self.assertIn('pipeline.yaml', message)

    def test_every_misplaced_setting_is_named_at_once(self) -> None:
        # Named in file order; the fixture writes its keys sorted.
        message = self.refused(agents={}, turn_timeout=5,
                               image={'from': 'x', 'setup': 'y'})
        self.assertIn('cannot set agents, image.from, turn_timeout.',
                      message)

    def test_a_misplaced_setting_is_refused_even_when_null(self) -> None:
        self.assertIn('cannot set stages.', self.refused(stages=None))

    def test_an_unknown_key_is_left_to_the_schema(self) -> None:
        self.assertIn("unknown key(s) 'on_blok'", self.refused(on_blok=1))

    def test_its_own_settings_load(self) -> None:
        self.base(image=_IMAGE)
        config = self.project(
            name='proj', egress=['crates.io'], guarded=['deny.toml'],
            image={'setup': 'make tools'}, verify={'command': 'make test'},
            disk={'per_vm_gb': 6},
        )
        self.assertEqual((config.name, config.egress), ('proj',
                                                        ('crates.io',)))


class TestTheBase(ExtendsTest):
    def test_each_project_setting_is_refused(self) -> None:
        only_project = _keys(tiers.PROJECT) - _keys(tiers.BASE)
        for setting in sorted(only_project):
            block, _, key = setting.partition('.')
            value = {key: 'x'} if key else 'x'
            with self.subTest(setting=setting):
                self.base(**{block: value})
                message = self.refused()
                self.assertIn(f'a base cannot set {setting}.', message)
                self.assertIn('base.yaml', message)

    def test_a_base_further_down_a_chain_is_held_to_it(self) -> None:
        self.write('shared/root.yaml', {'egress': ['crates.io']})
        self.base(extends='root.yaml')
        self.assertIn('root.yaml: a base cannot set egress.',
                      self.refused())

    def test_its_own_settings_load(self) -> None:
        self.base(image={**_IMAGE, 'claude_plugins': [], 'timeout': 60},
                  prewarm=False, publish={'branch': 'build'})
        config = self.project(image={'setup': 'make tools'})
        self.assertFalse(config.prewarm)


class TestPublishIsSplit(ExtendsTest):
    def setUp(self) -> None:
        super().setUp()
        self.base(publish={'branch': 'review'})

    def test_nothing_is_published_unless_the_project_asks(self) -> None:
        publish = self.project().publish
        self.assertEqual((publish.mode, publish.branch), ('none', 'review'))

    def test_a_projects_mode_keeps_the_bases_branch(self) -> None:
        publish = self.project(publish='local').publish
        self.assertEqual((publish.mode, publish.branch), ('local', 'review'))

    def test_a_base_may_not_set_the_mode(self) -> None:
        self.base(publish={'branch': 'review', 'mode': 'pr'})
        self.assertIn('a base cannot set publish.mode.', self.refused())

    def test_a_base_may_not_set_it_as_shorthand(self) -> None:
        self.base(publish='pr')
        self.assertIn('a base cannot set publish.mode.', self.refused())

    def test_a_project_may_not_set_the_branch(self) -> None:
        self.assertIn(
            'cannot set publish.branch.',
            self.refused(publish={'mode': 'pr', 'branch': 'build'}),
        )


class TestAFileThatExtendsNothing(unittest.TestCase):
    def test_it_may_hold_every_tier(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'pipeline.yaml'
            path.write_text(
                'repo: ./repo\nturn_timeout: 5\negress: [crates.io]\n'
                'publish: pr\n'
                + 'agents:\n  build: {template: coder}\n',
                encoding='utf-8',
            )
            config = load_pipeline(path)
        self.assertEqual((config.turn_timeout, config.publish.mode), (5, 'pr'))

    def test_the_base_fixture_is_a_base(self) -> None:
        self.assertEqual(tiers.misplaced(BASE, tiers.BASE), [])


if __name__ == '__main__':
    unittest.main()
