"""A pipeline read from a repository is held to its own folder.

Run: python -m unittest tests.test_pipeline_confine
"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from sbx_omnigent.pipeline.confine import AGENT_FILE_KEYS, FILE_KEYS
from sbx_omnigent.pipeline.document import AgentEntry, PipelineFile
from sbx_omnigent.pipeline.errors import PipelineError
from sbx_omnigent.pipeline.load import load_pipeline

_PIPELINE = """\
name: app
repo: https://github.com/o/r
{task}agents:
  plan: {{template: planner{agent}}}
  build: {{template: coder}}
stages:
  - {{id: plan, run: plan}}
  - {{id: build, run: build, write: true, needs: [plan]}}
"""

_BASE = """\
agents:
  plan: {template: planner, prompt_file: plan.md}
  build: {template: coder}
stages:
  - {id: plan, run: plan}
  - {id: build, run: build, write: true, needs: [plan]}
"""

_PROJECT = """\
name: app
repo: https://github.com/o/r
task: build it
extends: {base}
"""


class _ConfineCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.folder = self.root / 'repo' / 'omnigent'
        self.folder.mkdir(parents=True)
        self.outside = self.root / 'checkout'
        self.outside.mkdir()
        for folder in (self.folder, self.outside):
            (folder / 'brief.md').write_text('# brief\n', encoding='utf-8')
            (folder / 'plan.md').write_text('# plan\n', encoding='utf-8')
            (folder / 'skills').mkdir()
        self.bases = self.root / 'launcher' / 'pipelines'
        self.bases.mkdir(parents=True)
        (self.bases / 'base.yaml').write_text(_BASE, encoding='utf-8')
        (self.bases / 'plan.md').write_text('# base\n', encoding='utf-8')

    def load(
        self, *, extends: str = '', task: str = '', agent: str = ''
    ) -> None:
        path = self.folder / 'pipeline.yaml'
        path.write_text(
            _PROJECT.format(base=extends) if extends else _PIPELINE.format(
                task=f'task_file: {task}\n' if task else 'task: build it\n',
                agent=agent,
            ),
            encoding='utf-8',
        )
        load_pipeline(path, within=(self.folder, self.bases))


class TestInsideTheFolder(_ConfineCase):
    def test_files_beside_it_are_read(self) -> None:
        self.load(
            task='brief.md', agent=', prompt_file: plan.md, skills: skills'
        )

    def test_a_shipped_base_and_its_files_are_read(self) -> None:
        self.load(extends=str(self.bases / 'base.yaml'))


class TestOutsideTheFolder(_ConfineCase):
    def refused(self, **kw: str) -> str:
        with self.assertRaises(PipelineError) as caught:
            self.load(**kw)
        return str(caught.exception)

    def test_a_brief_above_it_is_refused(self) -> None:
        self.assertIn(
            'task_file', self.refused(task='../../checkout/brief.md')
        )

    def test_an_absolute_brief_is_refused(self) -> None:
        self.assertIn(
            'task_file', self.refused(task=str(self.outside / 'brief.md'))
        )

    def test_a_prompt_outside_is_refused(self) -> None:
        self.assertIn('prompt_file', self.refused(
            agent=f', prompt_file: {self.outside / "plan.md"}'
        ))

    def test_skills_outside_are_refused(self) -> None:
        self.assertIn('skills', self.refused(
            agent=f', skills: {self.outside / "skills"}'
        ))

    def test_a_base_outside_is_refused(self) -> None:
        (self.outside / 'base.yaml').write_text(_BASE, encoding='utf-8')
        self.assertIn('the pipeline', self.refused(
            extends=str(self.outside / 'base.yaml')
        ))

    def test_a_link_out_of_the_folder_is_refused(self) -> None:
        os.symlink(self.outside / 'brief.md', self.folder / 'linked.md')
        self.assertIn('task_file', self.refused(task='linked.md'))


class TestEveryFileKeyIsChecked(unittest.TestCase):
    """A key added later that names a file must be added here too."""

    def test_the_pipelines_file_keys(self) -> None:
        named = {
            key for key in PipelineFile.model_fields if key.endswith('_file')
        }
        self.assertEqual(named, set(FILE_KEYS))

    def test_an_agents_file_keys(self) -> None:
        named = {
            key for key in AgentEntry.model_fields
            if key.endswith('_file') or key == 'skills'
        }
        self.assertEqual(named, set(AGENT_FILE_KEYS))


class TestWithoutConfinement(_ConfineCase):
    def test_a_pipeline_may_name_any_file(self) -> None:
        path = self.folder / 'pipeline.yaml'
        path.write_text(_PIPELINE.format(
            task=f'task_file: {self.outside / "brief.md"}\n', agent='',
        ), encoding='utf-8')
        self.assertEqual(load_pipeline(path).task, '# brief\n')


if __name__ == '__main__':
    unittest.main()
