"""The image a run's agent VMs boot, recorded in the run's folder.

The runner records the run's pipeline image when it starts or resumes
the run, and the launcher reads it for every session that mounts one of
the run's nodes. The record is out of every VM's reach, and is trusted
only to name a local pipeline image.

Run: .venv/bin/python -m unittest tests.test_run_image
"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

import click

from sbx_omnigent import run_image

_LOCAL = 'localhost/omni-sbx-discover:0123456789abcdef'
_DEFAULT = 'ghcr.io/omnigent-ai/omnigent-host:v1'


class _Run(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.run_dir = Path(tmp.name) / 'runs' / 'p' / 'r1'
        self.node = self.run_dir / 'nodes' / 'build'
        self.node.mkdir(parents=True)
        self.record = self.run_dir / run_image.RECORD

    def booted(self, worktree: Path | None = None) -> str:
        return run_image.for_session(str(worktree or self.node), _DEFAULT)

    def refused(self) -> str:
        with self.assertRaises(click.ClickException) as cm:
            self.booted()
        return cm.exception.format_message()


class TestTheRecord(_Run):
    def test_a_runs_image_is_what_its_nodes_boot(self) -> None:
        self.record.write_text(run_image.render(_LOCAL), encoding='utf-8')
        self.assertEqual(self.booted(), _LOCAL)

    def test_a_record_of_no_image_boots_the_servers(self) -> None:
        self.record.write_text(run_image.render(None), encoding='utf-8')
        self.assertEqual(self.booted(), _DEFAULT)

    def test_no_record_boots_the_servers(self) -> None:
        self.assertEqual(self.booted(), _DEFAULT)

    def test_a_worktree_that_is_not_a_runs_node_boots_the_servers(
        self,
    ) -> None:
        self.record.write_text(run_image.render(_LOCAL), encoding='utf-8')
        swarm = self.run_dir / 'swarm-a'
        swarm.mkdir()
        self.assertEqual(self.booted(swarm), _DEFAULT)

    def test_only_a_local_pipeline_image_can_be_rendered(self) -> None:
        for image in (_DEFAULT, 'localhost/omni-sbx-p:latest',
                      'localhost/other:0123456789abcdef'):
            with self.subTest(image=image), self.assertRaises(ValueError):
                run_image.render(image)


class TestAnUntrustworthyRecord(_Run):
    def test_a_registry_image_is_refused(self) -> None:
        self.record.write_text(
            '{"version": 1, "image": "ghcr.io/evil/host:1"}', 'utf-8'
        )
        self.assertIn('not a local pipeline image', self.refused())

    def test_a_link_is_refused_never_followed(self) -> None:
        elsewhere = self.run_dir / 'elsewhere.json'
        elsewhere.write_text(run_image.render(_LOCAL), encoding='utf-8')
        os.symlink(elsewhere, self.record)
        self.assertIn('cannot read', self.refused())

    def test_a_folder_is_refused(self) -> None:
        self.record.mkdir()
        self.assertIn('not a regular file', self.refused())

    def test_a_malformed_record_is_refused(self) -> None:
        for body in ('{not json', '[]', '{"image": 7}',
                     '{"version": 2, "image": null}',
                     '{"version": 1, "image": null, "extra": 1}'):
            with self.subTest(body=body):
                self.record.write_text(body, encoding='utf-8')
                self.assertIn('not a run image record', self.refused())


if __name__ == '__main__':
    unittest.main()
