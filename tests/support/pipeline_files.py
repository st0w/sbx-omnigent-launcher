"""A shared base and a project file that extends it, written to disk.

The ``extends:`` and tier tests both load a project file merged onto a
base in a scratch folder.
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
BASE = {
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
}


class ExtendsTest(unittest.TestCase):
    """Writes ``shared/base.yaml``; loads ``proj/pipeline.yaml``."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.write('shared/base.yaml', BASE)

    def write(self, name: str, data: object) -> Path:
        """:returns: *name* under the scratch folder, holding *data*."""
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(yaml.safe_dump(data), encoding='utf-8')
        return path

    def base(self, **keys: object) -> None:
        """Rewrite the base as :data:`BASE` plus *keys*."""
        self.write('shared/base.yaml', {**BASE, **keys})

    def project(self, **keys: object) -> PipelineConfig:
        """Load ``proj/pipeline.yaml``: the base, plus *keys*."""
        return load_pipeline(self.write('proj/pipeline.yaml', {
            'extends': '../shared/base.yaml', 'repo': './repo', **keys,
        }))

    def refused(self, **keys: object) -> str:
        """:returns: Why the project file with *keys* is refused."""
        with self.assertRaises(PipelineError) as caught:
            self.project(**keys)
        return str(caught.exception)
