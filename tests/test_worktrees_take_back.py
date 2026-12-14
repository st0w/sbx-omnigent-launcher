"""A runner takes a node's tree back before its git touches it."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path

from sbx_omnigent.worktrees import WorktreeManager, _run_default


def _init_repo(path: Path) -> None:
    path.mkdir(parents=True)
    for args in (
        ['init', '-b', 'main'],
        ['config', 'user.email', 't@t'],
        ['config', 'user.name', 't'],
    ):
        subprocess.run(
            ['git', '-C', str(path), *args], check=True, capture_output=True
        )
    (path / 'README.md').write_text('base\n', encoding='utf-8')
    for args in (['add', '-A'], ['commit', '-m', 'init']):
        subprocess.run(
            ['git', '-C', str(path), *args], check=True, capture_output=True
        )


class TestTakingTreesBack(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix='wt-back-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        _init_repo(self.tmp / 'src')
        #: ``('share', path)`` for each share, ``('git', path)`` for
        #: each git command run in a tree.
        self.events: list[tuple[str, str]] = []
        self.mgr = WorktreeManager(
            canonical_root=str(self.tmp / 'canon'),
            worktree_root=str(self.tmp / 'wt'),
            run=self._run,
            share_tree=lambda path: self.events.append(('share', path)),
        )
        self.mgr.create_run('run1', str(self.tmp / 'src'))
        self.tree = self.mgr.create_node_worktree('run1', 'build')
        (Path(self.tree) / 'new.py').write_text('x\n', encoding='utf-8')

    def _run(
        self,
        cmd: list[str],
        *,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
    ) -> str:
        if cmd[:2] == ['git', '-C']:
            self.events.append(('git', cmd[2]))
        return _run_default(cmd, cwd=cwd, env=env)

    def first_touch(self, call: Callable[[], object]) -> tuple[str, str]:
        """:returns: What happened first in the tree during *call*."""
        self.events.clear()
        call()
        touched = [e for e in self.events if e[1] == self.tree]
        self.assertTrue(touched, 'nothing touched the tree')
        return touched[0]

    def test_each_git_step_on_a_node_shares_its_tree_first(self) -> None:
        mgr = self.mgr
        steps: dict[str, Callable[[], object]] = {
            'node_is_dirty': lambda: mgr.node_is_dirty('run1', 'build'),
            'node_matches_hub': lambda: mgr.node_matches_hub('run1', 'build'),
            'node_ahead_of_hub': lambda: mgr.node_ahead_of_hub(
                'run1', 'build'
            ),
            'wait_for_node_settle': lambda: mgr.wait_for_node_settle(
                'run1', 'build', timeout=0.05, poll=0.01
            ),
            'commit_node': lambda: mgr.commit_node(
                'run1', 'build', message='m'
            ),
        }
        for name, step in steps.items():
            with self.subTest(step=name):
                self.assertEqual(self.first_touch(step), ('share', self.tree))

    def test_every_poll_of_the_settle_wait_shares(self) -> None:
        self.events.clear()
        self.mgr.wait_for_node_settle(
            'run1', 'build', timeout=0.2, stable_window=10.0, poll=0.01
        )
        shares = self.events.count(('share', self.tree))
        self.assertGreater(shares, 2)

    def test_merging_into_a_node_shares_it_first(self) -> None:
        self.mgr.commit_node('run1', 'build', message='m')
        other = self.mgr.create_node_worktree('run1', 'other')
        (Path(other) / 'o.py').write_text('o\n', encoding='utf-8')
        self.mgr.commit_node('run1', 'other', message='o')

        def step() -> None:
            self.mgr.merge_node_into(
                'run1', source_node='other', target_node='build'
            )

        self.assertEqual(self.first_touch(step), ('share', self.tree))

    def test_reseeding_a_node_shares_it_first(self) -> None:
        up = self.mgr.create_node_worktree('run1', 'up')
        (Path(up) / 'u.py').write_text('u\n', encoding='utf-8')
        self.mgr.commit_node('run1', 'up', message='u')

        def step() -> None:
            self.mgr.reseed_node_worktree('run1', 'build', 'up')

        self.assertEqual(self.first_touch(step), ('share', self.tree))

    def test_a_tracked_file_is_read_or_written_after_a_share(self) -> None:
        self.events.clear()
        self.mgr.write_tracked_file(self.tree, 'docs/plan.md', 'plan\n')
        self.mgr.read_tracked_file(self.tree, 'docs/plan.md')
        self.assertEqual(
            self.events, [('share', self.tree), ('share', self.tree)]
        )

    def test_a_tree_is_shared_before_it_is_removed(self) -> None:
        self.events.clear()
        self.assertEqual(
            self.mgr.dispose_node_worktrees('run1', ['build']), 1
        )
        self.assertEqual(self.events, [('share', self.tree)])

    def test_a_missing_tree_is_never_shared(self) -> None:
        shutil.rmtree(self.tree)
        self.events.clear()
        self.assertFalse(self.mgr.node_is_dirty('run1', 'build'))
        self.assertEqual(self.events, [])

    def test_without_a_sharer_nothing_is_asked(self) -> None:
        mgr = WorktreeManager(
            canonical_root=str(self.tmp / 'canon'),
            worktree_root=str(self.tmp / 'wt'),
        )
        self.assertTrue(mgr.commit_node('run1', 'build', message='m'))


if __name__ == '__main__':
    unittest.main()
