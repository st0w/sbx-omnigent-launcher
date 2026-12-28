"""Real-git tests: a push takes the base's workflows along first."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import click

from sbx_omnigent.base_sync import bring_base_workflows
from sbx_omnigent.worktrees import WorktreeManager

_URL = 'https://github.com/o/r'
_BRANCH = 'pl/r1/build'
_CI = '.github/workflows/ci.yml'
#: Git with no host or user configuration, so a developer's own
#: settings (signing, hooks, a default branch) never reach a test.
_ENV = {
    **os.environ,
    'GIT_CONFIG_GLOBAL': os.devnull,
    'GIT_CONFIG_NOSYSTEM': '1',
}


def _run(cmd: list[str], **_kw: object) -> str:
    """:returns: A command's output; raises as the launcher's runner."""
    proc = subprocess.run(
        cmd, capture_output=True, text=True, env=_ENV, check=False
    )
    if proc.returncode != 0:
        raise click.ClickException(
            f'command failed (rc={proc.returncode}): {" ".join(cmd)}\n'
            f'{proc.stderr.strip()}'
        )
    return proc.stdout


def _git(cwd: Path | str, *args: str) -> str:
    """:returns: A git command's output in *cwd*, as user ``t``."""
    return _run([
        'git', '-C', str(cwd), '-c', 'user.name=t', '-c', 'user.email=t@t',
        *args,
    ])


def _write(root: Path | str, relpath: str, text: str) -> None:
    """Write *text* to *relpath* under *root*, making its folders."""
    path = Path(root) / relpath
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')


def _commit(root: Path | str, message: str) -> None:
    """Commit everything in *root*."""
    _git(root, 'add', '-A')
    _git(root, 'commit', '-q', '-m', message)


class _Repos(unittest.TestCase):
    """GitHub as a bare repository, a run's hub, and a node's clone.

    ``github`` stands in for the repository at :data:`_URL`: every
    command is sent with the URL replaced by its path. ``upstream`` is
    a person's checkout of it, where changes to ``main`` are made.
    """

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix='base-sync-'))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.upstream = self.tmp / 'upstream'
        _run(['git', 'init', '-q', '-b', 'main', str(self.upstream)])
        _write(self.upstream, 'README.md', 'one\ntwo\n')
        _write(self.upstream, _CI, 'on: push\n')
        _commit(self.upstream, 'start')
        self.github = self.tmp / 'github.git'
        _run([
            'git', 'clone', '-q', '--bare', str(self.upstream),
            str(self.github),
        ])
        _git(self.upstream, 'remote', 'add', 'origin', str(self.github))
        self.hub = self.tmp / 'hub'
        _run(['git', 'clone', '-q', str(self.github), str(self.hub)])
        self.clone = self.tmp / 'clone'
        _run(['git', 'clone', '-q', str(self.hub), str(self.clone)])
        _git(self.clone, 'switch', '-q', '-c', _BRANCH)
        _write(self.clone, 'plan.md', '# plan\n')
        _commit(self.clone, 'the plan')
        _git(self.clone, 'push', '-q', 'origin', _BRANCH)
        self.published: list[list[str]] = []
        self.said: list[str] = []

    def on_main(self, relpath: str, text: str) -> None:
        """Change *relpath* on GitHub's ``main``, as a merge would."""
        _write(self.upstream, relpath, text)
        _commit(self.upstream, f'change {relpath}')
        _git(self.upstream, 'push', '-q', 'origin', 'main')

    def run_publish(self, cmd: list[str]) -> str:
        """Run *cmd* as the publish identity, against ``github``."""
        self.published.append(cmd)
        return _run([str(self.github) if c == _URL else c for c in cmd])

    def bring(self, url: str = _URL) -> bool:
        """:returns: What :func:`bring_base_workflows` returned."""
        return bring_base_workflows(
            str(self.clone), _BRANCH, url, 'main',
            run=_run, run_publish=self.run_publish, echo=self.said.append,
        )

    def hub_tip(self) -> str:
        """:returns: The node branch's tip on the hub."""
        return _git(self.hub, 'rev-parse', _BRANCH).strip()

    def at_hub(self, relpath: str) -> str:
        """:returns: *relpath* as the hub's node branch holds it."""
        return _git(self.hub, 'show', f'{_BRANCH}:{relpath}')


class TestAWorkflowChangeOnTheBase(_Repos):
    def test_the_base_is_merged_in(self) -> None:
        self.on_main(_CI, 'on: pull_request\n')
        self.assertTrue(self.bring())
        self.assertEqual(self.at_hub(_CI), 'on: pull_request\n')

    def test_the_branchs_own_work_is_kept(self) -> None:
        self.on_main(_CI, 'on: pull_request\n')
        self.bring()
        self.assertEqual(self.at_hub('plan.md'), '# plan\n')

    def test_the_bases_tip_becomes_an_ancestor(self) -> None:
        self.on_main(_CI, 'on: pull_request\n')
        tip = _git(self.github, 'rev-parse', 'main').strip()
        self.bring()
        _git(self.hub, 'merge-base', '--is-ancestor', tip, _BRANCH)

    def test_a_workflow_the_base_added_counts(self) -> None:
        self.on_main('.github/workflows/new.yml', 'on: push\n')
        self.assertTrue(self.bring())

    def test_it_says_what_it_merged_and_why(self) -> None:
        self.on_main(_CI, 'on: pull_request\n')
        self.bring()
        self.assertIn('changed its workflows', self.said[0])

    def test_the_fetch_carries_the_publish_identity(self) -> None:
        self.on_main(_CI, 'on: pull_request\n')
        self.bring()
        self.assertIn(_URL, self.published[0])


class TestNothingToBringAlong(_Repos):
    def test_an_unchanged_base_merges_nothing(self) -> None:
        before = self.hub_tip()
        self.assertFalse(self.bring())
        self.assertEqual(self.hub_tip(), before)

    def test_a_base_that_moved_elsewhere_merges_nothing(self) -> None:
        self.on_main('README.md', 'one\nthree\n')
        before = self.hub_tip()
        self.assertFalse(self.bring())
        self.assertEqual(self.hub_tip(), before)

    def test_a_push_that_is_not_to_github_reads_nothing(self) -> None:
        self.assertFalse(self.bring(str(self.github)))
        self.assertEqual(self.published, [])

    def test_a_failed_fetch_leaves_the_push_as_it_was(self) -> None:
        def refuse(cmd: list[str]) -> str:
            raise click.ClickException('could not read from remote')

        before = self.hub_tip()
        made = bring_base_workflows(
            str(self.clone), _BRANCH, _URL, 'main',
            run=_run, run_publish=refuse, echo=self.said.append,
        )
        self.assertFalse(made)
        self.assertEqual(self.hub_tip(), before)

    def test_a_failed_fetch_is_said(self) -> None:
        def refuse(cmd: list[str]) -> str:
            raise click.ClickException('could not read from remote')

        bring_base_workflows(
            str(self.clone), _BRANCH, _URL, 'main',
            run=_run, run_publish=refuse, echo=self.said.append,
        )
        self.assertIn('could not read from remote', self.said[0])


class TestAMergeThatConflicts(_Repos):
    def setUp(self) -> None:
        super().setUp()
        _write(self.clone, 'README.md', 'one\nmine\n')
        _commit(self.clone, 'mine')
        _git(self.clone, 'push', '-q', 'origin', _BRANCH)
        self.on_main('README.md', 'one\ntheirs\n')
        self.on_main(_CI, 'on: pull_request\n')

    def bring_refused(self) -> str:
        """:returns: The refusal's message."""
        with self.assertRaises(click.ClickException) as caught:
            self.bring()
        return caught.exception.format_message()

    def test_it_is_refused_naming_the_file(self) -> None:
        self.assertIn('README.md', self.bring_refused())

    def test_it_names_the_bases_commit(self) -> None:
        tip = _git(self.github, 'rev-parse', 'main').strip()
        self.assertIn(tip[:12], self.bring_refused())

    def test_nothing_is_pushed(self) -> None:
        before = self.hub_tip()
        self.bring_refused()
        self.assertEqual(self.hub_tip(), before)

    def test_the_clone_is_left_with_no_merge_under_way(self) -> None:
        self.bring_refused()
        self.assertFalse((self.clone / '.git' / 'MERGE_HEAD').exists())


class TestPublishingANode(unittest.TestCase):
    """``publish_node`` brings the base's workflows before it pushes."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix='base-sync-pub-'))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.src = self.tmp / 'src'
        _run(['git', 'init', '-q', '-b', 'main', str(self.src)])
        _write(self.src, _CI, 'on: push\n')
        _commit(self.src, 'start')
        self.github = self.tmp / 'github.git'
        _run(['git', 'clone', '-q', '--bare', str(self.src),
              str(self.github)])
        self.mgr = WorktreeManager(
            canonical_root=str(self.tmp / 'canon'),
            worktree_root=str(self.tmp / 'wt'),
            run=self.send,
        )
        self.mgr.create_run('r1', str(self.src))
        wt = self.mgr.create_node_worktree('r1', 'build')
        _write(wt, 'n.py', 'n\n')
        self.mgr.commit_node('r1', 'build', message='n')

    def send(self, cmd: list[str], **kw: object) -> str:
        """Run *cmd* with GitHub's URL sent to the bare repository."""
        return _run([str(self.github) if c == _URL else c for c in cmd])

    def publish(self) -> None:
        """Push the node's branch to GitHub, without a pull request."""
        with mock.patch.object(click, 'echo'):
            self.mgr.publish_node(
                'r1', 'build', _URL, title='t', body='b', open_pr=False,
            )

    def test_the_pushed_branch_carries_the_bases_workflows(self) -> None:
        _write(self.src, _CI, 'on: pull_request\n')
        _commit(self.src, 'bump')
        _git(self.src, 'push', '-q', str(self.github), 'main')
        self.publish()
        self.assertEqual(
            _git(self.github, 'show', f'pipeline/r1:{_CI}'),
            'on: pull_request\n',
        )

    def test_an_unchanged_base_pushes_the_branch_as_it_is(self) -> None:
        tip = self.mgr.hub_branch_tip('r1', 'build')
        self.publish()
        self.assertEqual(
            _git(self.github, 'rev-parse', 'pipeline/r1').strip(), tip,
        )


if __name__ == '__main__':
    unittest.main()
