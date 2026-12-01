"""A pipeline file is checked against its declared shape (#163).

Every key it may have is declared on a pydantic model. These tests hold
the file to that shape: unknown keys are refused at every level, every
refusal is in the launcher's words, and a key set to null still means
the key is unset.

Run: .venv/bin/python -m unittest tests.test_pipeline_schema
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import yaml

from sbx_omnigent.pipeline.document import AgentEntry, PipelineFile
from sbx_omnigent.pipeline.errors import PipelineError
from sbx_omnigent.pipeline.image_spec import ImageSpec
from sbx_omnigent.pipeline.load import load_pipeline
from sbx_omnigent.pipeline.model import (
    DiskSpec,
    PipelineConfig,
    PipelineStage,
    PublishSpec,
    Subtask,
)
from sbx_omnigent.pipeline.schema import FileModel, file_keys
from sbx_omnigent.verify_spec import VerifySpec

#: The smallest file that loads: one writer and its default review.
_BASE: dict[str, object] = {
    'repo': './p',
    'agents': {'a': {'template': 'coder'}},
}

#: A value no key takes: not a string, number, flag, mapping or name.
_WRONG = [[]]


class _FileTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)

    def load(self, data: object) -> PipelineConfig:
        path = Path(self._tmp.name) / 'pipeline.yaml'
        path.write_text(yaml.safe_dump(data), encoding='utf-8')
        return load_pipeline(path)

    def refused(self, data: object) -> str:
        with self.assertRaises(PipelineError) as caught:
            self.load(data)
        return str(caught.exception)


def _stage(**keys: object) -> dict[str, object]:
    """A file with one stage, running agent ``a``, plus *keys*."""
    return {**_BASE, 'stages': [{'id': 'build', 'run': 'a', **keys}]}


class TestUnknownKeysAreRefused(_FileTest):
    def test_at_the_top_level(self) -> None:
        message = self.refused({**_BASE, 'on_blok': 'build'})
        self.assertTrue(
            message.startswith("pipeline: unknown key(s) 'on_blok'"),
            message,
        )
        self.assertIn('expected version, name, repo,', message)

    def test_in_every_block(self) -> None:
        cases = {
            "agent 'a': unknown key(s) 'modle'": {
                **_BASE, 'agents': {'a': {'template': 'coder', 'modle': 'x'}},
            },
            "stage 'build': unknown key(s) 'on_blok'": _stage(on_blok='b'),
            "stage 'b1': unknown key(s) 'writ'": {
                **_BASE,
                'stages': [{
                    'id': 'race',
                    'parallel': [{'id': 'b1', 'run': 'a', 'writ': True}],
                }],
            },
            "publish: unknown key(s) 'brnch'": {
                **_BASE, 'publish': {'mode': 'pr', 'brnch': 'x'},
            },
            "verify: unknown key(s) 'usr'": {
                **_BASE, 'verify': {'command': 't', 'usr': 'x'},
            },
            "image: unknown key(s) 'cpu'": {
                **_BASE, 'image': {'from': 'i', 'setup': 's', 'cpu': 2},
            },
            "disk: unknown key(s) 'per_vm'": {
                **_BASE, 'disk': {'per_vm': 1},
            },
            "subtasks[0]: unknown key(s) 'name'": {
                **_BASE,
                'subtasks': [{'id': 'm0', 'title': 't', 'name': 'x'}],
            },
        }
        for expected, data in cases.items():
            with self.subTest(expected):
                self.assertIn(expected, self.refused(data))

    def test_the_refusal_lists_what_the_block_takes(self) -> None:
        self.assertIn(
            'expected from, setup, cpus, memory, timeout, claude_plugins',
            self.refused(
                {**_BASE, 'image': {'from': 'i', 'setup': 's', 'cpu': 2}}
            ),
        )

    def test_a_python_field_name_is_not_a_key(self) -> None:
        # The file spells these `from` and `timeout`; the launcher's
        # own names for them are not a second spelling.
        cases = {
            "stage 'build': unknown key(s) 'from_branch'":
                _stage(from_branch='x'),
            "verify: unknown key(s) 'timeout_s'":
                {**_BASE, 'verify': {'command': 't', 'timeout_s': 5}},
            "image: unknown key(s) 'base'":
                {**_BASE, 'image': {'from': 'i', 'setup': 's', 'base': 'b'}},
        }
        for expected, data in cases.items():
            with self.subTest(expected):
                self.assertIn(expected, self.refused(data))

    def test_the_launcher_still_builds_models_by_field_name(self) -> None:
        stage = PipelineStage(id='x', run=('a',), from_branch='b')
        self.assertEqual(stage.from_branch, 'b')
        self.assertEqual(VerifySpec(command='t', timeout_s=5).timeout_s, 5)


#: Every block, the file that sets its key *k* to *v*, and how the
#: refusal names that key.
_BLOCKS: tuple[tuple[type[FileModel], object, object], ...] = (
    (
        PipelineFile,
        lambda k, v: {**_BASE, k: v},
        lambda k: 'stage #0' if k == 'stages' else k,
    ),
    (
        AgentEntry,
        lambda k, v: {**_BASE, 'agents': {'a': {'template': 'coder', k: v}}},
        lambda k: f"agent 'a' {k}",
    ),
    (
        PipelineStage,
        lambda k, v: _stage(**{k: v}),
        lambda k: {'id': 'stage #0 id', 'parallel': 'stage #0'}.get(
            k, f"stage 'build' {k}"
        ),
    ),
    (
        PublishSpec,
        lambda k, v: {**_BASE, 'publish': {'mode': 'pr', k: v}},
        lambda k: f'publish.{k}',
    ),
    (
        VerifySpec,
        lambda k, v: {**_BASE, 'verify': {'command': 't', k: v}},
        lambda k: f'verify.{k}',
    ),
    (
        ImageSpec,
        lambda k, v: {**_BASE, 'image': {'from': 'i', 'setup': 's', k: v}},
        lambda k: f'image.{k}',
    ),
    (
        DiskSpec,
        lambda k, v: {**_BASE, 'disk': {k: v}},
        lambda k: f'disk.{k}',
    ),
    (
        Subtask,
        lambda k, v: {
            **_BASE, 'subtasks': [{'id': 'm0', 'title': 't', k: v}],
        },
        lambda k: f'subtasks[0].{k}',
    ),
)


class TestEveryRefusalIsInTheLaunchersWords(_FileTest):
    def test_every_key_of_every_block(self) -> None:
        # pydantic's own wording ("Input should be a valid string")
        # names neither the stage nor the agent, so every key's type
        # refuses in the launcher's words instead.
        for model, file_with, named in _BLOCKS:
            for key in file_keys(model):
                with self.subTest(block=model.__name__, key=key):
                    message = self.refused(file_with(key, _WRONG))
                    self.assertNotIn('Input should', message)
                    self.assertNotIn('[type=', message)
                    self.assertTrue(
                        message.startswith(named(key)), message
                    )


class TestNullMeansUnset(_FileTest):
    def test_a_null_key_takes_its_default(self) -> None:
        config = self.load({
            **_BASE,
            'publish': None,
            'disk': None,
            'prewarm': None,
            'stages': [{'id': 'build', 'run': 'a', 'write': None,
                        'needs': None}],
        })
        self.assertEqual(config.publish, PublishSpec())
        self.assertEqual(config.disk, DiskSpec())
        self.assertTrue(config.prewarm)
        self.assertFalse(config.stages[0].write)

    def test_a_null_required_key_is_missing(self) -> None:
        self.assertEqual(
            self.refused({**_BASE, 'repo': None}), 'repo is required'
        )


class TestTheShapeOfAStage(_FileTest):
    def test_a_parallel_stage_sets_only_id_and_parallel(self) -> None:
        message = self.refused({
            **_BASE,
            'stages': [{
                'id': 'race',
                'gate': 'consensus',
                'parallel': [{'id': 'b1', 'run': 'a', 'write': True}],
            }],
        })
        self.assertIn(
            "stage 'race': a parallel stage sets only id and parallel, "
            'not gate',
            message,
        )

    def test_a_flag_is_true_or_false_and_nothing_else(self) -> None:
        self.assertEqual(
            self.refused(_stage(write=1)),
            "stage 'build' write must be true or false, not 1",
        )

    def test_a_stage_without_an_id_is_named_by_its_position(self) -> None:
        config = self.load({**_BASE, 'stages': [{'run': 'a'}]})
        self.assertEqual(config.stages[0].id, 'stage-0')


class TestEveryProblemIsNamedAtOnce(_FileTest):
    def test_one_line_per_problem(self) -> None:
        message = self.refused({
            **_BASE,
            'turn_timeout': 0,
            'egress': ['https://x'],
            'disk': {'per_vm_gb': -1},
        })
        self.assertEqual(
            message.splitlines(),
            [
                'egress[0] must be a host or host:port, e.g. '
                "'sh.rustup.rs' or 'deb.debian.org:80', not 'https://x'",
                'turn_timeout must be a positive number',
                'disk.per_vm_gb must not be negative',
            ],
        )


class TestTheFileFormatVersion(_FileTest):
    def test_version_1_loads(self) -> None:
        self.assertEqual(self.load({**_BASE, 'version': 1}).repo, './p')

    def test_any_other_version_is_refused(self) -> None:
        for bad in (2, '1', True):
            with self.subTest(bad=bad):
                self.assertEqual(
                    self.refused({**_BASE, 'version': bad}),
                    f'version must be 1, not {bad!r}',
                )


if __name__ == '__main__':
    unittest.main()
