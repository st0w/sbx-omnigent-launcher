"""The runner has the pipeline's image ready before the run (#38)."""

from __future__ import annotations

import contextlib
import io
import shutil
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import click
from click.testing import CliRunner, Result

from sbx_omnigent import egress
from sbx_omnigent import image as sbx_image
from sbx_omnigent.pipeline import image_spec, load, model
from sbx_omnigent.runner import cli
from sbx_omnigent.runner.preflight.egress import read_operator_egress
from sbx_omnigent.runner.preflight.sandbox import ensure_pipeline_image
from tests.support.host import isolate_from_host
from tests.support.sbx_vms import direct_access

_LINEAR = """\
name: app
repo: ./proj
publish: local
task: |
  add parse_ports
agents:
  build: {template: coder}
stages:
  - {id: build, run: build, write: true}
"""

_WITH_IMAGE = _LINEAR + """\
image:
  from: ghcr.io/omnigent-ai/omnigent-host:v0.20.0
  setup: apt-get install -y jq
"""

_WITH_PLUGIN = _WITH_IMAGE + """\
  claude_plugins: [absent@nowhere]
"""


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix='img-pre-'))
        self.addCleanup(shutil.rmtree, self.root, True)
        isolate_from_host(self, self.root)
        (self.root / 'w').mkdir()
        self.wt = str(self.root / 'w')

    def cfg(self, text: str = _WITH_IMAGE) -> model.PipelineConfig:
        path = self.root / 'pipeline.yaml'
        path.write_text(text, encoding='utf-8')
        return load.load_pipeline(path)

    def tag(self) -> str:
        tag = image_spec.image_tag(self.cfg())
        assert tag is not None
        return tag


class TestThePipelineImageIsReadyBeforeTheRun(_Base):
    """Built once per recipe, by this runner's own sbx."""

    def _ensure(self, text: str = _WITH_IMAGE, *, built: bool = True,
                build_error: Exception | None = None):
        cfg = self.cfg(text)
        out = io.StringIO()
        with mock.patch.object(
            sbx_image, 'image_built', return_value=built
        ) as is_built, mock.patch.object(
            sbx_image, 'build_image', side_effect=build_error
        ) as build, contextlib.redirect_stdout(out):
            tag = ensure_pipeline_image(
                cfg, direct_access(self.wt, ('pypi.org',))
            )
        return tag, is_built, build, out.getvalue()

    def test_a_pipeline_without_one_does_nothing(self) -> None:
        tag, is_built, build, _out = self._ensure(_LINEAR)
        self.assertIsNone(tag)
        is_built.assert_not_called()
        build.assert_not_called()

    def test_a_built_image_is_reused(self) -> None:
        tag, _is_built, build, out = self._ensure()
        build.assert_not_called()
        self.assertEqual(tag, self.tag())
        self.assertIn(f'[image] using {tag}', out)

    def test_a_missing_image_is_built_with_the_operators_list(self) -> None:
        tag, _is_built, build, out = self._ensure(built=False)
        kwargs = build.call_args.kwargs
        self.assertEqual(
            (kwargs['tag'], kwargs['spec'], kwargs['egress']),
            (self.tag(), self.cfg().image, ('pypi.org',)),
        )
        self.assertRegex(kwargs['name'], r'^image-build-app-[0-9a-f]{6}$')
        self.assertEqual(tag, self.tag())
        self.assertIn('[image] building', out)
        self.assertIn(f'[image] built {tag}', out)

    def test_a_failed_build_stops_the_run(self) -> None:
        with self.assertRaises(click.ClickException) as caught:
            self._ensure(
                built=False,
                build_error=sbx_image.ImageError(
                    'image.setup failed (exit 2)'
                ),
            )
        self.assertIn('image.setup failed', caught.exception.format_message())

    def test_a_plugin_that_cannot_be_read_stops_the_run(self) -> None:
        with self.assertRaises(click.ClickException) as caught:
            self._ensure(_WITH_PLUGIN, built=False)
        self.assertIn('absent@nowhere', caught.exception.format_message())

    def test_a_build_in_progress_is_waited_for_not_repeated(self) -> None:
        held = sbx_image.try_build_lock(self.wt)
        assert held is not None
        state = {'built': False}

        def finish() -> None:
            state['built'] = True
            sbx_image.release_build_lock(held)

        timer = threading.Timer(0.3, finish)
        with mock.patch.object(
            sbx_image, 'image_built', side_effect=lambda _t: state['built']
        ), mock.patch.object(sbx_image, 'build_image') as build, \
                contextlib.redirect_stdout(io.StringIO()) as out:
            timer.start()
            ensure_pipeline_image(self.cfg(), direct_access(self.wt))
        timer.join()
        build.assert_not_called()
        said = out.getvalue()
        self.assertIn('being built elsewhere', said)
        # Waited for before any room is set aside to build it again.
        self.assertIn('[image] using', said)
        self.assertNotIn('[image] building', said)

    def test_no_lock_is_held_once_it_is_ready(self) -> None:
        self._ensure(built=False)
        lock = sbx_image.try_build_lock(self.wt)
        self.assertIsNotNone(lock)
        if lock is not None:
            sbx_image.release_build_lock(lock)

    def test_an_image_alone_needs_no_list_before_the_build(self) -> None:
        # The build reads it where it runs: here, or in the sbx service.
        self.assertIsNone(read_operator_egress(self.cfg(), self.wt))


class TestTheCommandBuildsIt(_Base):
    def _main(self, *, built: bool,
              build_error: Exception | None = None) -> tuple[
                  Result, mock.Mock, mock.Mock]:
        egress.publish_policy(self.wt, ('pypi.org',))
        cfg_path = self.root / 'pipeline.yaml'
        cfg_path.write_text(_WITH_IMAGE, encoding='utf-8')
        with mock.patch.object(cli, 'preflight_sbx'), \
                mock.patch.object(cli, 'preflight_disk'), \
                mock.patch.object(cli, 'preflight_codex_auth'), \
                mock.patch.object(cli, 'preflight_codex_login'), \
                mock.patch.object(cli, 'install_agents', return_value={}), \
                mock.patch.object(
                    sbx_image, 'image_built', return_value=built
                ), \
                mock.patch.object(
                    sbx_image, 'build_image', side_effect=build_error
                ) as build, \
                mock.patch.object(cli, '_drive') as drive:
            res = CliRunner().invoke(cli.main, [
                '-c', str(cfg_path),
                '--canonical-root', str(self.root / 'c'),
                '--worktree-root', self.wt,
                '--skip-agy-check',
            ])
        return res, build, drive

    def test_it_builds_before_the_run(self) -> None:
        res, build, drive = self._main(built=False)
        self.assertEqual(res.exit_code, 0, res.output)
        build.assert_called_once()
        drive.assert_called_once()

    def test_the_run_boots_the_tag_it_built(self) -> None:
        res, _build, drive = self._main(built=False)
        self.assertEqual(res.exit_code, 0, res.output)
        self.assertEqual(drive.call_args.kwargs['pipeline_image'], self.tag())

    def test_it_stops_when_the_build_fails(self) -> None:
        res, _build, drive = self._main(
            built=False, build_error=sbx_image.ImageError('setup failed')
        )
        self.assertEqual(res.exit_code, 1)
        self.assertIn('setup failed', res.output)
        drive.assert_not_called()


if __name__ == '__main__':
    unittest.main()
