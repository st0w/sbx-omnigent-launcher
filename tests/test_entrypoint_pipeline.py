"""The retired ``omni-sbx server --pipeline`` flag.

Run: .venv/bin/python -m unittest discover -s tests
"""

from __future__ import annotations

import contextlib
import io
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from sbx_omnigent import entrypoint as E
from sbx_omnigent import server_pipeline as SP
from tests.support.vm_host import pretend_host_memory


class TestExtractPipelineFlag(unittest.TestCase):
    def test_long_flag(self) -> None:
        argv, p = SP.extract_pipeline_flag(['server', '--pipeline', 'x.yaml'])
        self.assertEqual(argv, ['server'])
        self.assertEqual(p, 'x.yaml')

    def test_short_flag(self) -> None:
        argv, p = SP.extract_pipeline_flag(['server', '-P', 'y.yaml'])
        self.assertEqual((argv, p), (['server'], 'y.yaml'))

    def test_equals_form(self) -> None:
        argv, p = SP.extract_pipeline_flag(['server', '--pipeline=z.yaml'])
        self.assertEqual((argv, p), (['server'], 'z.yaml'))

    def test_absent(self) -> None:
        argv, p = SP.extract_pipeline_flag(['server', '-c', 'cfg.yaml'])
        self.assertEqual(argv, ['server', '-c', 'cfg.yaml'])
        self.assertIsNone(p)

    def test_missing_value_raises(self) -> None:
        with self.assertRaises(SystemExit):
            SP.extract_pipeline_flag(['server', '--pipeline'])

    def test_last_occurrence_wins(self) -> None:
        _, p = SP.extract_pipeline_flag(
            ['--pipeline', 'a.yaml', '--pipeline', 'b.yaml']
        )
        self.assertEqual(p, 'b.yaml')

    def test_strips_only_the_flag(self) -> None:
        argv, _ = SP.extract_pipeline_flag(
            ['server', '-c', 'cfg.yaml', '--pipeline', 'p.yaml', '--port', '9']
        )
        self.assertEqual(argv, ['server', '-c', 'cfg.yaml', '--port', '9'])


class TestTheRetiredFlag(unittest.TestCase):
    """The server no longer loads a pipeline file.

    Each run installs its own agents and boots its own image, so one
    server serves every pipeline. A server unit that still passes the
    flag keeps starting.
    """

    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix='ep-flag-'))
        self.addCleanup(shutil.rmtree, self.root, True)
        pretend_host_memory(self)

    def start(self, *argv: str) -> tuple[mock.Mock, str]:
        stderr = io.StringIO()
        with mock.patch.object(E, 'install_sbx_provider'), \
                mock.patch.object(E, 'register_bundled_agents'), \
                mock.patch.object(E, 'warn_on_global_allow_rules'), \
                mock.patch.object(E, 'cli') as cli, \
                mock.patch.object(sys, 'argv', ['omni-sbx', *argv]), \
                contextlib.redirect_stderr(stderr):
            E.main()
            self.argv = list(sys.argv)
        return cli, stderr.getvalue()

    def test_the_flag_is_ignored_and_says_so(self) -> None:
        cli, said = self.start('server', '--pipeline', 'p.yaml', '-c', 'c')
        cli.assert_called_once_with()
        self.assertEqual(self.argv, ['omni-sbx', 'server', '-c', 'c'])
        self.assertIn('--pipeline p.yaml is ignored', said)
        self.assertIn('remove the flag', said)

    def test_without_the_flag_nothing_is_said(self) -> None:
        _cli, said = self.start('server', '-c', 'c')
        self.assertNotIn('--pipeline', said)

    def test_agents_boot_the_configured_image(self) -> None:
        # Unless a run's own record names its pipeline image: see
        # tests/test_run_image.py.
        deployment = E._build_sbx_config({
            'server_url': 'http://host.docker.internal:6767',
            'sbx': {'worktree_root': str(self.root / 'wt'),
                    'image': 'example.invalid/host:2'},
        })
        launcher = deployment.launcher_factory()
        self.assertEqual(launcher._image, 'example.invalid/host:2')


if __name__ == '__main__':
    unittest.main()
