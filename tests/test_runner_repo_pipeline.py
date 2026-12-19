"""A pipeline read from its repository, at one commit.

Run: python -m unittest tests.test_runner_repo_pipeline
"""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import click

from sbx_omnigent.runner.pipeline_source import RECORD, PipelineSource
from sbx_omnigent.runner.repo_pipeline import (
    RepoPipeline,
    in_repo_path,
    read_pipeline,
)

_REPO = 'https://github.com/o/r'

_PIPELINE = """\
name: app
repo: {repo}
{extra}task_file: brief.md
agents:
  plan: {{template: planner}}
  build: {{template: coder, skills: skills}}
stages:
  - {{id: plan, run: plan}}
  - {{id: build, run: build, write: true, needs: [plan]}}
"""


def _git(cwd: str | Path, *args: str) -> str:
    return subprocess.run(
        ['git', '-C', str(cwd), *args],
        check=True, capture_output=True, text=True,
    ).stdout.strip()


class _RepoCase(unittest.TestCase):
    """An upstream repository with a pipeline, and a mirror of it."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.up = self.root / 'up'
        self.up.mkdir()
        _git(self.up, 'init', '-q', '-b', 'main')
        _git(self.up, 'config', 'user.email', 'test@example.invalid')
        _git(self.up, 'config', 'user.name', 'test')
        self.write()
        echo = mock.patch('click.echo')
        echo.start()
        self.addCleanup(echo.stop)

    def write(self, *, repo: str = _REPO, extra: str = '') -> str:
        """Commit a pipeline folder; :returns: the commit."""
        folder = self.up / 'omnigent'
        (folder / 'skills').mkdir(parents=True, exist_ok=True)
        (folder / 'skills' / 'SKILL.md').write_text('# s\n', encoding='utf-8')
        (folder / 'brief.md').write_text('# the brief\n', encoding='utf-8')
        (folder / 'pipeline.yaml').write_text(
            _PIPELINE.format(repo=repo, extra=extra), encoding='utf-8'
        )
        (self.up / 'outside.md').write_text('# outside\n', encoding='utf-8')
        _git(self.up, 'add', '-A')
        _git(self.up, 'commit', '-qm', 'pipeline', '--allow-empty')
        return _git(self.up, 'rev-parse', 'HEAD')

    def mirror(self) -> str:
        path = self.root / 'mirror.git'
        if not path.exists():
            subprocess.run(
                ['git', 'clone', '-q', '--mirror', str(self.up), str(path)],
                check=True,
            )
        else:
            _git(path, 'fetch', '-q', '--prune', 'origin')
        return str(path)

    def read(
        self, path: str = 'omnigent/pipeline.yaml', *, at: str | None = None
    ) -> RepoPipeline:
        found = read_pipeline(self.mirror(), _REPO, path, at=at)
        self.addCleanup(found.release)
        return found


class TestReadingIt(_RepoCase):
    def test_it_is_read_at_the_default_branchs_commit(self) -> None:
        found = self.read()
        self.assertEqual(
            found.source,
            PipelineSource(
                repo=_REPO,
                path='omnigent/pipeline.yaml',
                branch='main',
                commit=_git(self.up, 'rev-parse', 'HEAD'),
            ),
        )

    def test_the_files_beside_it_are_read(self) -> None:
        self.assertEqual(self.read().config.task, '# the brief\n')

    def test_its_skills_stay_readable_until_released(self) -> None:
        found = self.read()
        skills = found.config.agents['build'].skills_dir
        assert skills is not None
        self.assertTrue((skills / 'SKILL.md').is_file())
        found.release()
        self.assertFalse(skills.exists())

    def test_only_its_own_folder_is_written(self) -> None:
        found = self.read()
        tree = Path(found.folder.name) / 'tree'
        self.assertEqual(os.listdir(tree), ['omnigent'])


class TestRefusals(_RepoCase):
    def refused(self, path: str = 'omnigent/pipeline.yaml') -> str:
        with self.assertRaises(click.ClickException) as caught:
            self.read(path)
        return caught.exception.format_message()

    def test_a_file_outside_its_folder(self) -> None:
        self.write(extra='context_file: ../outside.md\n')
        self.assertIn('context_file', self.refused())

    def test_a_pipeline_for_another_repository(self) -> None:
        self.write(repo='/srv/checkout')
        self.assertIn(f'set it to {_REPO}', self.refused())

    def test_a_pipeline_for_another_branch(self) -> None:
        self.write(extra='base_branch: release\n')
        self.assertIn('base_branch', self.refused())

    def test_a_path_not_in_the_repository(self) -> None:
        self.assertIn(
            'there is no folder nowhere',
            self.refused('nowhere/pipeline.yaml'),
        )

    def test_a_link_in_its_folder(self) -> None:
        os.symlink('../outside.md', self.up / 'omnigent' / 'linked.md')
        self.write()
        self.assertIn('linked.md', self.refused())

    def test_a_repository_not_on_github(self) -> None:
        with self.assertRaisesRegex(click.ClickException, 'github.com'):
            read_pipeline(self.mirror(), '/srv/checkout', 'p.yaml')

    def test_a_refusal_leaves_no_folder(self) -> None:
        self.write(extra='context_file: ../outside.md\n')
        made: list[str] = []
        real = tempfile.TemporaryDirectory

        def recorded(prefix: str) -> tempfile.TemporaryDirectory[str]:
            folder = real(prefix=prefix)
            made.append(folder.name)
            return folder

        with mock.patch('tempfile.TemporaryDirectory', recorded):
            self.refused()
        self.assertFalse(os.path.exists(made[0]))


class TestTheStart(_RepoCase):
    def setUp(self) -> None:
        super().setUp()
        self.found = self.read()
        self.later = self.write(extra='context: moved on\n')
        self.hub = self.root / 'hub'
        subprocess.run(
            [
                'git', 'clone', '-q', '--no-checkout', self.mirror(),
                str(self.hub),
            ],
            check=True,
        )
        self.worktrees = mock.Mock(name='worktrees')
        self.worktrees.write_run_artifact.return_value = True

    def test_the_run_builds_on_the_commit_read(self) -> None:
        self.assertEqual(_git(self.hub, 'rev-parse', 'main'), self.later)
        self.found.source.start(str(self.hub), self.worktrees, 'r1')
        self.assertEqual(
            _git(self.hub, 'rev-parse', 'main'), self.found.source.commit
        )

    def test_the_run_records_where_it_was_read(self) -> None:
        self.found.source.start(str(self.hub), self.worktrees, 'r1')
        run_id, name, text = self.worktrees.write_run_artifact.call_args.args
        self.assertEqual(
            (run_id, name, PipelineSource.model_validate_json(text)),
            ('r1', RECORD, self.found.source),
        )


class TestReadingItAgain(_RepoCase):
    """A resumed run reads its pipeline at the commit it began at."""

    def test_it_is_read_at_that_commit_once_the_branch_moved(self) -> None:
        first = _git(self.up, 'rev-parse', 'HEAD')
        self.write(extra='context: moved on\n')
        found = self.read(at=first)
        self.assertEqual(
            (found.source.commit, found.config.context),
            (first, None),
        )

    def test_a_commit_on_another_branch_is_refused(self) -> None:
        _git(self.up, 'switch', '-q', '-c', 'unreviewed')
        elsewhere = self.write(extra='context: not merged\n')
        _git(self.up, 'switch', '-q', 'main')
        with self.assertRaisesRegex(click.ClickException, 'not on main'):
            self.read(at=elsewhere)

    def test_a_commit_the_repository_lacks_is_refused(self) -> None:
        with self.assertRaisesRegex(click.ClickException, 'not on main'):
            self.read(at='b' * 40)


class TestThePath(unittest.TestCase):
    def test_a_yaml_file_inside_the_repository_is_taken(self) -> None:
        for value in ('pipeline.yaml', 'omnigent/pipeline.live.yml'):
            with self.subTest(value=value):
                self.assertEqual(in_repo_path(value), value)

    def test_anything_else_is_refused(self) -> None:
        for value in (
            '', '/etc/pipeline.yaml', '../pipeline.yaml', 'a/../p.yaml',
            'a//p.yaml', './p.yaml', 'a\\p.yaml', 'omnigent/',
            'pipeline.json',
        ):
            with (
                self.subTest(value=value),
                self.assertRaises(click.BadParameter),
            ):
                in_repo_path(value)


if __name__ == '__main__':
    unittest.main()
