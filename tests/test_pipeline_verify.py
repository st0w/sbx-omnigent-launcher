"""The ``verify:`` block: what it may say, and the command it renders.

Run: python -m unittest tests.test_pipeline_verify
"""

from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from sbx_omnigent.pipeline.errors import PipelineError
from sbx_omnigent.pipeline.load import load_pipeline
from sbx_omnigent.pipeline.model import PipelineConfig
from sbx_omnigent.verify_spec import VerifySpec

_BASE = 'repo: ./p\nagents:\n  a: {template: coder}\nverify:\n'


class _LoadTest(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)

    def load(self, verify: str) -> PipelineConfig:
        path = self.root / 'pipeline.yaml'
        path.write_text(_BASE + verify, encoding='utf-8')
        return load_pipeline(path)

    def refused(self, verify: str) -> str:
        with self.assertRaises(PipelineError) as caught:
            self.load(verify)
        return str(caught.exception)


class TestTheGateUser(_LoadTest):
    def test_a_plain_username_is_kept(self) -> None:
        cfg = self.load('  command: make check\n  user: gate\n')
        assert cfg.verify is not None
        self.assertEqual(cfg.verify.user, 'gate')

    def test_unset_keeps_the_image_default(self) -> None:
        cfg = self.load('  command: make check\n')
        assert cfg.verify is not None
        self.assertIsNone(cfg.verify.user)

    def test_root_is_refused(self) -> None:
        said = self.refused('  command: make check\n  user: root\n')
        self.assertIn('must not be root', said)

    def test_uid_zero_is_refused(self) -> None:
        for value in ('0', "'0'"):
            with self.subTest(value=value):
                said = self.refused(
                    f'  command: make check\n  user: {value}\n'
                )
                self.assertIn('must not be root', said)

    def test_anything_but_a_plain_username_is_refused(self) -> None:
        for value in (
            '1000', "'1000'", 'gate:gate', 'Gate', '-gate', "''",
            'false', '[gate]', "'gate; rm -rf /'", 'a' * 33,
        ):
            with self.subTest(value=value):
                said = self.refused(
                    f'  command: make check\n  user: {value}\n'
                )
                self.assertIn('plain username', said)

    def test_the_longest_plain_username_is_kept(self) -> None:
        cfg = self.load(f'  command: make check\n  user: _{"a" * 31}\n')
        assert cfg.verify is not None
        self.assertEqual(cfg.verify.user, '_' + 'a' * 31)


class TestUnknownKeys(_LoadTest):
    def test_a_misspelt_key_is_refused(self) -> None:
        said = self.refused('  command: make check\n  usr: gate\n')
        self.assertIn("unknown key(s) 'usr'", said)

    def test_the_refusal_lists_what_is_allowed(self) -> None:
        said = self.refused('  command: make check\n  usr: gate\n')
        self.assertIn('user', said.split('expected', 1)[1])

    def test_every_documented_key_is_accepted(self) -> None:
        cfg = self.load(
            '  command: c {coverage_min}\n  setup: s\n  demo: d\n'
            '  coverage_min: 95\n  timeout: 60\n  image: img:tag\n'
            "  cpus: 2\n  memory: '4g'\n  user: gate\n"
        )
        self.assertIsNotNone(cfg.verify)


class TestRendering(unittest.TestCase):
    def test_the_threshold_is_substituted_not_formatted(self) -> None:
        # A real shell command is full of braces (${VAR}, awk),
        # str.format would corrupt or raise on them.
        spec = VerifySpec(
            command="cov --min {coverage_min} && awk '{print $1}' f",
            coverage_min=95.0,
        )
        self.assertEqual(
            spec.rendered(), "cov --min 95 && awk '{print $1}' f"
        )

    def test_the_threshold_survives_brace_heavy_commands(self) -> None:
        # The reason substitution is a literal replace: real commands
        # carry shell and JSON braces that str.format would corrupt or
        # raise on. Go has no threshold flag at all, so it compares the
        # number in awk; a jest threshold IS json.
        cases = {
            "awk '/^total:/ {if ($3+0 < {coverage_min}) exit 1}'":
                "awk '/^total:/ {if ($3+0 < 95) exit 1}'",
            'jest --coverageThreshold=\'{"global":{"lines":'
            "{coverage_min}}}'":
                'jest --coverageThreshold=\'{"global":{"lines":95}}\'',
        }
        for command, want in cases.items():
            with self.subTest(command=command):
                spec = VerifySpec(command=command, coverage_min=95.0)
                self.assertEqual(spec.rendered(), want)

    def test_the_threshold_keeps_a_fractional_value(self) -> None:
        spec = VerifySpec(command='c {coverage_min}', coverage_min=99.5)
        self.assertEqual(spec.rendered(), 'c 99.5')


if __name__ == '__main__':
    unittest.main()
