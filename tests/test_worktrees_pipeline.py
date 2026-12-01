"""Real-git tests for the branch-as-artifact pipeline worktrees.

These exercise WorktreeManager's pipeline methods against actual git
repos (isolated per-writer worktrees, branch inheritance, judge
comparison trees, merge, publish). Run:

    .venv/bin/python -m unittest tests.test_worktrees_pipeline
"""

from __future__ import annotations

import contextlib
import io
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import click

from sbx_omnigent.tracked_issues import TrackedIssue
from sbx_omnigent.worktrees import WorktreeManager


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ['git', '-C', str(cwd), *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout


def _init_repo(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ['git', 'init', '-b', 'main', str(path)],
        check=True,
        capture_output=True,
    )
    _git(path, 'config', 'user.email', 't@t')
    _git(path, 'config', 'user.name', 't')
    (path / 'README.md').write_text('base\n', encoding='utf-8')
    _git(path, 'add', '-A')
    _git(path, 'commit', '-m', 'init')


def _leave_git_probe(worktree: str | Path) -> None:
    """What a failed ``git update-index --test-untracked-cache`` leaves.

    Omnigent's runner runs that probe in the agent's repository, and on
    an sbx mount it fails and leaves its scratch folder (seen live as
    ``mtime-test-BqTsi1/newfile`` and ``new-dir/new``).
    """
    probe = Path(worktree) / 'mtime-test-BqTsi1'
    (probe / 'new-dir').mkdir(parents=True)
    (probe / 'newfile').write_text('data', encoding='utf-8')
    (probe / 'new-dir' / 'new').write_text('', encoding='utf-8')


def _files(path: str | Path) -> list[str]:
    return sorted(
        p.name for p in Path(path).iterdir() if p.name != '.git'
    )


def _head(path: str) -> str:
    return _git(Path(path), 'rev-parse', '--abbrev-ref', 'HEAD').strip()


class TestPipelineWorktrees(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix='wt-pl-'))
        self.src = self.tmp / 'src'
        _init_repo(self.src)
        self.mgr = WorktreeManager(
            canonical_root=str(self.tmp / 'canon'),
            worktree_root=str(self.tmp / 'wt'),
            default_branch='main',
        )
        self.repo = str(self.src)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_create_node_from_base(self) -> None:
        self.mgr.create_run('run1', self.repo)
        wt = self.mgr.create_node_worktree('run1', 'build')
        self.assertTrue(Path(wt).is_dir())
        self.assertIn('README.md', _files(wt))
        self.assertEqual(_head(wt), 'pl/run1/build')

    def test_commit_node_clean_then_dirty(self) -> None:
        self.mgr.create_run('run1', self.repo)
        wt = self.mgr.create_node_worktree('run1', 'build')
        self.assertFalse(
            self.mgr.commit_node('run1', 'build', message='m')
        )  # clean tree
        (Path(wt) / 'new.py').write_text('x', encoding='utf-8')
        made = self.mgr.commit_node(
            'run1', 'build', message='add', author='Coder <c@x>'
        )
        self.assertTrue(made)
        log = _git(Path(wt), 'log', '--format=%an|%s', '-1')
        self.assertEqual(log.strip(), 'Coder|add')

    def test_an_agents_own_commit_still_reaches_the_hub(self) -> None:
        # THE bug. Agents run `git commit` inside their own VM. When one
        # has already committed everything, the tree is clean here — and
        # the old early return skipped the push, so the work stayed in
        # the node's clone and the hub never saw it. Everything
        # downstream reads the HUB, so the branch looked untouched: the
        # no-op guard reported "changed 0 file(s)" on a real refactor
        # and failed the run three times over.
        self.mgr.create_run('run1', self.repo)
        wt = Path(self.mgr.create_node_worktree('run1', 'build'))
        seed = self.mgr.hub_branch_tip('run1', 'build')

        (wt / 'impl.py').write_text('real work\n', encoding='utf-8')
        _git(wt, 'add', '-A')
        _git(wt, '-c', 'user.name=agent', '-c', 'user.email=a@x',
             'commit', '-m', 'agent committed this itself')

        # Nothing left for the orchestrator to commit...
        self.assertEqual(_git(wt, 'status', '--porcelain').strip(), '')
        # ...but the hub must still end up with the work.
        self.assertTrue(self.mgr.commit_node('run1', 'build', message='m'))
        self.assertNotEqual(self.mgr.hub_branch_tip('run1', 'build'), seed)
        self.assertIn(
            'impl.py',
            self.mgr.node_diff_files('run1', 'build', against='main'),
        )

    def test_a_genuinely_untouched_branch_still_reads_as_untouched(self):
        # The guard must keep catching a writer that really did nothing;
        # pushing unconditionally must not manufacture a diff.
        self.mgr.create_run('run1', self.repo)
        self.mgr.create_node_worktree('run1', 'build')
        seed = self.mgr.hub_branch_tip('run1', 'build')
        self.assertFalse(self.mgr.commit_node('run1', 'build', message='m'))
        self.assertEqual(self.mgr.hub_branch_tip('run1', 'build'), seed)
        self.assertEqual(
            self.mgr.node_diff_files('run1', 'build', against='main'), []
        )

    def test_the_hub_tip_is_reported_not_the_clones(self) -> None:
        # The two answers differ exactly when work has not been pushed —
        # which is the state this whole bug lived in.
        self.mgr.create_run('run1', self.repo)
        wt = Path(self.mgr.create_node_worktree('run1', 'build'))
        (wt / 'x.py').write_text('x\n', encoding='utf-8')
        _git(wt, 'add', '-A')
        _git(wt, '-c', 'user.name=a', '-c', 'user.email=a@x',
             'commit', '-m', 'unpushed')
        local = _git(wt, 'rev-parse', 'HEAD').strip()
        self.assertNotEqual(self.mgr.hub_branch_tip('run1', 'build'), local)
        self.mgr.commit_node('run1', 'build', message='m')
        self.assertEqual(self.mgr.hub_branch_tip('run1', 'build'), local)

    def test_an_unknown_branch_has_no_hub_tip(self) -> None:
        self.mgr.create_run('run1', self.repo)
        self.assertIsNone(self.mgr.hub_branch_tip('run1', 'never-ran'))

    def test_git_s_probe_folder_is_never_committed(self) -> None:
        self.mgr.create_run('run1', self.repo)
        wt = self.mgr.create_node_worktree('run1', 'build')
        _leave_git_probe(wt)
        (Path(wt) / 'net.py').write_text('code\n', encoding='utf-8')
        self.assertTrue(self.mgr.commit_node('run1', 'build', message='m'))
        tracked = _git(Path(wt), 'ls-files').split()
        self.assertIn('net.py', tracked)
        self.assertFalse(
            [t for t in tracked if t.startswith('mtime-test-')], tracked
        )

    def test_git_s_probe_folder_alone_is_not_a_change(self) -> None:
        # The settle-wait reads `git status`: the leftover must not look
        # like the agent's first write.
        self.mgr.create_run('run1', self.repo)
        wt = self.mgr.create_node_worktree('run1', 'build')
        _leave_git_probe(wt)
        self.assertEqual(
            _git(Path(wt), 'status', '--porcelain').strip(), ''
        )
        self.assertFalse(self.mgr.commit_node('run1', 'build', message='m'))

    def test_only_git_s_probe_name_is_excluded(self) -> None:
        # A project folder that merely starts alike is still committed,
        # and so is a nested one: git makes its probe at the top only.
        self.mgr.create_run('run1', self.repo)
        wt = Path(self.mgr.create_node_worktree('run1', 'build'))
        (wt / 'mtime-tests').mkdir()
        (wt / 'mtime-tests' / 'a.py').write_text('x\n', encoding='utf-8')
        (wt / 'src' / 'mtime-test-abc').mkdir(parents=True)
        (wt / 'src' / 'mtime-test-abc' / 'b.py').write_text(
            'y\n', encoding='utf-8'
        )
        self.assertTrue(self.mgr.commit_node('run1', 'build', message='m'))
        tracked = _git(wt, 'ls-files').split()
        self.assertIn('mtime-tests/a.py', tracked)
        self.assertIn('src/mtime-test-abc/b.py', tracked)

    def test_the_exclude_entry_is_written_once(self) -> None:
        # A replaced node is re-cloned; a staged task file appends to
        # the same list.
        self.mgr.create_run('run1', self.repo)
        wt = self.mgr.create_node_worktree('run1', 'build')
        self.mgr.write_ignored_file(wt, 'OMNI_TASK.md', 'do it')
        wt = self.mgr.create_node_worktree('run1', 'build', replace=True)
        self.mgr.write_ignored_file(wt, 'OMNI_TASK.md', 'again')
        exclude = (Path(wt) / '.git' / 'info' / 'exclude').read_text(
            encoding='utf-8'
        ).split()
        self.assertEqual(exclude.count('/mtime-test-*/'), 1)
        self.assertEqual(exclude.count('OMNI_TASK.md'), 1)

    def test_write_ignored_file_hidden_from_git_and_commit(self) -> None:
        # A staged agy task file is readable by the agent but invisible
        # to git: absent from `git status` (so the settle-wait never
        # mistakes it for the agent's output) and never committed (so it
        # never lands on the branch or gets published).
        self.mgr.create_run('run1', self.repo)
        wt = self.mgr.create_node_worktree('run1', 'build')
        self.mgr.write_ignored_file(wt, 'OMNI_TASK.md', 'do it\nline2\n')
        self.assertEqual(
            (Path(wt) / 'OMNI_TASK.md').read_text(encoding='utf-8'),
            'do it\nline2\n',
        )
        # git ignores it entirely: clean status, and a no-op commit.
        self.assertEqual(
            _git(Path(wt), 'status', '--porcelain').strip(), ''
        )
        self.assertFalse(self.mgr.commit_node('run1', 'build', message='m'))
        # a real edit still commits — without the task file.
        (Path(wt) / 'net.py').write_text('code\n', encoding='utf-8')
        self.assertTrue(self.mgr.commit_node('run1', 'build', message='impl'))
        tracked = _git(Path(wt), 'ls-files').split()
        self.assertIn('net.py', tracked)
        self.assertNotIn('OMNI_TASK.md', tracked)

    def test_write_ignored_file_idempotent_and_overwrites(self) -> None:
        # Re-staging updates the content but never duplicates the ignore
        # entry (a session can be driven more than once).
        self.mgr.create_run('run1', self.repo)
        wt = self.mgr.create_node_worktree('run1', 'build')
        self.mgr.write_ignored_file(wt, 'OMNI_TASK.md', 'first')
        self.mgr.write_ignored_file(wt, 'OMNI_TASK.md', 'second')
        exclude = (
            Path(wt) / '.git' / 'info' / 'exclude'
        ).read_text(encoding='utf-8')
        self.assertEqual(exclude.count('OMNI_TASK.md'), 1)
        self.assertEqual(
            (Path(wt) / 'OMNI_TASK.md').read_text(encoding='utf-8'), 'second'
        )

    def test_write_ignored_file_rejects_non_bare_name(self) -> None:
        self.mgr.create_run('run1', self.repo)
        wt = self.mgr.create_node_worktree('run1', 'build')
        for bad in ('../evil', 'sub/dir', '', '..'):
            with self.assertRaises(click.ClickException):
                self.mgr.write_ignored_file(wt, bad, 'x')

    def test_inheritance_from_upstream(self) -> None:
        self.mgr.create_run('run1', self.repo)
        tdd = self.mgr.create_node_worktree('run1', 'tests')
        (Path(tdd) / 'test_x.py').write_text('t\n', encoding='utf-8')
        self.mgr.commit_node('run1', 'tests', message='tests')
        build = self.mgr.create_node_worktree(
            'run1', 'build', from_node='tests'
        )
        # The downstream writer inherits the upstream node's work.
        self.assertIn('test_x.py', _files(build))
        self.assertEqual(_head(build), 'pl/run1/build')

    def test_reseed_picks_up_upstream_committed_after_prewarm(self) -> None:
        # Pre-warm order: a downstream writer's worktree is created (VM
        # boots) while its upstream is still at base; the upstream
        # commits later. reseed moves the downstream onto the upstream's
        # real tip so the early-booted VM sees its files before driving.
        self.mgr.create_run('run1', self.repo)
        tests = self.mgr.create_node_worktree('run1', 'tests')
        impl = self.mgr.create_node_worktree(
            'run1', 'impl-a', from_node='tests'
        )
        # impl seeded from tests@base — no test file yet.
        self.assertNotIn('test_x.py', _files(impl))
        # tests does its work and commits (its branch advances on hub).
        (Path(tests) / 'test_x.py').write_text('t\n', encoding='utf-8')
        self.mgr.commit_node('run1', 'tests', message='tests')
        # reseed impl onto the now-committed tests tip.
        self.mgr.reseed_node_worktree('run1', 'impl-a', 'tests')
        self.assertIn('test_x.py', _files(impl))
        self.assertEqual(_head(impl), 'pl/run1/impl-a')  # still its branch
        # impl's own commit now sits exactly 1 above tests (ff).
        (Path(impl) / 'net.py').write_text('code\n', encoding='utf-8')
        self.mgr.commit_node('run1', 'impl-a', message='impl')
        ahead = _git(
            Path(impl), 'rev-list', '--count', 'origin/pl/run1/tests..HEAD'
        ).strip()
        self.assertEqual(ahead, '1')

    def test_a_recut_keeps_its_own_work_when_it_holds_the_seed(
        self,
    ) -> None:
        # The resume case this inheritance exists for: the node's
        # branch is its seed plus its own partial commit, so re-cutting
        # from that branch keeps the work the failed attempt did.
        self.mgr.create_run('run1', self.repo)
        tests = self.mgr.create_node_worktree('run1', 'tests')
        (Path(tests) / 'test_x.py').write_text('t\n', encoding='utf-8')
        self.mgr.commit_node('run1', 'tests', message='tests')
        impl = self.mgr.create_node_worktree(
            'run1', 'impl-a', from_node='tests'
        )
        (Path(impl) / 'partial.py').write_text('half\n', encoding='utf-8')
        self.mgr.commit_node('run1', 'impl-a', message='partial')
        again = self.mgr.create_node_worktree(
            'run1', 'impl-a', from_node='tests', replace=True
        )
        self.assertIn('partial.py', _files(again))
        self.assertIn('test_x.py', _files(again))

    def test_a_recut_refuses_a_branch_that_predates_its_seed(self) -> None:
        # A writer pre-warmed during planning is cut while its seed is
        # still at base. If the run ends before it is driven, its
        # branch holds NONE of the frozen tests — and a resume that
        # inherited that branch would build against no contract at all,
        # with nothing saying so.
        self.mgr.create_run('run1', self.repo)
        tests = self.mgr.create_node_worktree('run1', 'tests')
        # impl-a is cut BEFORE tests commits: its branch is base.
        self.mgr.create_node_worktree('run1', 'impl-a')
        (Path(tests) / 'test_x.py').write_text('t\n', encoding='utf-8')
        self.mgr.commit_node('run1', 'tests', message='tests')
        again = self.mgr.create_node_worktree(
            'run1', 'impl-a', from_node='tests', replace=True
        )
        # The seed wins: a stale branch is not a reason to drop the
        # contract the competitor is held to.
        self.assertIn('test_x.py', _files(again))

    def test_branch_contains_reports_the_seed_honestly(self) -> None:
        self.mgr.create_run('run1', self.repo)
        tests = self.mgr.create_node_worktree('run1', 'tests')
        (Path(tests) / 'test_x.py').write_text('t\n', encoding='utf-8')
        self.mgr.commit_node('run1', 'tests', message='tests')
        self.mgr.create_node_worktree('run1', 'holds', from_node='tests')
        self.mgr.create_node_worktree('run1', 'lacks')
        self.assertTrue(
            self.mgr.branch_contains('run1', 'holds', ancestor='tests')
        )
        self.assertFalse(
            self.mgr.branch_contains('run1', 'lacks', ancestor='tests')
        )

    def test_branch_contains_is_false_for_a_branch_that_is_not_there(
        self,
    ) -> None:
        # Unknowable is not the same as true: a missing branch must
        # never read as "the contract is present".
        self.mgr.create_run('run1', self.repo)
        self.mgr.create_node_worktree('run1', 'tests')
        self.assertFalse(
            self.mgr.branch_contains('run1', 'ghost', ancestor='tests')
        )

    def test_a_review_snapshot_is_the_branch_not_the_worktree(
        self,
    ) -> None:
        # Reviewers mounted the writer's LIVE clone, which the writer's
        # session can still be editing. A snapshot is a separate tree
        # at the branch tip, so a writer still working cannot change
        # what a reviewer is reading.
        self.mgr.create_run('run1', self.repo)
        impl = self.mgr.create_node_worktree('run1', 'impl-a')
        (Path(impl) / 'done.py').write_text('shipped\n', encoding='utf-8')
        self.mgr.commit_node('run1', 'impl-a', message='impl')
        snap = self.mgr.create_review_snapshot('run1', 'impl-a', label='r1')
        self.assertNotEqual(Path(snap), Path(impl))
        self.assertIn('done.py', _files(snap))

    def test_a_snapshot_excludes_work_that_is_not_committed(self) -> None:
        # The property the whole change turns on: what a reviewer sees
        # is exactly what the judge will clone, not whatever the
        # writer's tree happens to hold this second.
        self.mgr.create_run('run1', self.repo)
        impl = self.mgr.create_node_worktree('run1', 'impl-a')
        (Path(impl) / 'done.py').write_text('shipped\n', encoding='utf-8')
        self.mgr.commit_node('run1', 'impl-a', message='impl')
        (Path(impl) / 'midflight.py').write_text('wip\n', encoding='utf-8')
        snap = self.mgr.create_review_snapshot('run1', 'impl-a', label='r1')
        self.assertIn('done.py', _files(snap))
        self.assertNotIn('midflight.py', _files(snap))

    def test_a_snapshot_is_disposable_by_label(self) -> None:
        self.mgr.create_run('run1', self.repo)
        self.mgr.create_node_worktree('run1', 'impl-a')
        self.mgr.commit_node('run1', 'impl-a', message='impl')
        snap = self.mgr.create_review_snapshot('run1', 'impl-a', label='r1')
        self.assertEqual(
            self.mgr.dispose_node_worktrees('run1', ['r1']), 1
        )
        self.assertFalse(Path(snap).exists())

    def test_node_ahead_of_hub_sees_a_commit_the_agent_made_itself(
        self,
    ) -> None:
        # Agents run `git commit` inside their own VM. That leaves the
        # clone ahead of the hub with a CLEAN tree, which every
        # dirtiness check reads as "nothing to do".
        self.mgr.create_run('run1', self.repo)
        impl = self.mgr.create_node_worktree('run1', 'impl-a')
        self.assertFalse(self.mgr.node_ahead_of_hub('run1', 'impl-a'))
        (Path(impl) / 'own.py').write_text('mine\n', encoding='utf-8')
        _git(Path(impl), 'add', '-A')
        _git(Path(impl), '-c', 'user.email=a@a', '-c', 'user.name=a',
             'commit', '-m', 'the agent committed this itself')
        self.assertTrue(self.mgr.node_ahead_of_hub('run1', 'impl-a'))
        self.assertEqual(self.mgr._porcelain(impl), '')
        # Committing it through the manager pushes it to the hub.
        self.mgr.commit_node('run1', 'impl-a', message='reconciled')
        self.assertFalse(self.mgr.node_ahead_of_hub('run1', 'impl-a'))

    def test_a_committed_clone_matches_the_hub(self) -> None:
        # A resume reclaims a finished writer's clone only on this: the
        # hub must hold everything the clone does (#29).
        self.mgr.create_run('run1', self.repo)
        impl = self.mgr.create_node_worktree('run1', 'impl-a')
        (Path(impl) / 'impl.py').write_text('x\n', encoding='utf-8')
        self.mgr.commit_node('run1', 'impl-a', message='impl')
        self.assertTrue(self.mgr.node_matches_hub('run1', 'impl-a'))

    def test_ignored_build_output_does_not_count_as_work(self) -> None:
        self.mgr.create_run('run1', self.repo)
        impl = self.mgr.create_node_worktree('run1', 'impl-a')
        (Path(impl) / '.gitignore').write_text('target/\n', encoding='utf-8')
        self.mgr.commit_node('run1', 'impl-a', message='impl')
        (Path(impl) / 'target').mkdir()
        (Path(impl) / 'target' / 'bin').write_text('b\n', encoding='utf-8')
        self.assertTrue(self.mgr.node_matches_hub('run1', 'impl-a'))

    def test_uncommitted_work_does_not_match(self) -> None:
        self.mgr.create_run('run1', self.repo)
        impl = self.mgr.create_node_worktree('run1', 'impl-a')
        (Path(impl) / 'impl.py').write_text('x\n', encoding='utf-8')
        self.mgr.commit_node('run1', 'impl-a', message='impl')
        (Path(impl) / 'late.py').write_text('late\n', encoding='utf-8')
        self.assertFalse(self.mgr.node_matches_hub('run1', 'impl-a'))

    def test_a_commit_the_hub_never_saw_does_not_match(self) -> None:
        self.mgr.create_run('run1', self.repo)
        impl = self.mgr.create_node_worktree('run1', 'impl-a')
        (Path(impl) / 'impl.py').write_text('x\n', encoding='utf-8')
        self.mgr.commit_node('run1', 'impl-a', message='impl')
        (Path(impl) / 'own.py').write_text('mine\n', encoding='utf-8')
        _git(Path(impl), 'add', '-A')
        _git(Path(impl), '-c', 'user.email=a@a', '-c', 'user.name=a',
             'commit', '-m', 'the agent committed this itself')
        self.assertFalse(self.mgr.node_matches_hub('run1', 'impl-a'))

    def test_no_hub_branch_or_no_clone_does_not_match(self) -> None:
        self.mgr.create_run('run1', self.repo)
        self.mgr.create_node_worktree('run1', 'impl-a')
        _git(Path(self.mgr._run_repo('run1')), 'branch', '-D',
             'pl/run1/impl-a')
        self.assertFalse(self.mgr.node_matches_hub('run1', 'impl-a'))
        self.assertFalse(self.mgr.node_matches_hub('run1', 'never-cut'))

    def test_the_settle_fingerprint_notices_a_second_edit(self) -> None:
        # `git status --porcelain` prints ' M f.py' for one edit and
        # for ten, so a writer still rewriting files it already touched
        # read as settled after the stable window.
        self.mgr.create_run('run1', self.repo)
        impl = self.mgr.create_node_worktree('run1', 'impl-a')
        target = Path(impl) / 'README.md'
        target.write_text('first\n', encoding='utf-8')
        once = self.mgr._tree_fingerprint(impl)
        target.write_text('second, quite different\n', encoding='utf-8')
        twice = self.mgr._tree_fingerprint(impl)
        self.assertEqual(
            self.mgr._porcelain(impl), self.mgr._porcelain(impl)
        )
        self.assertNotEqual(once, twice)

    def test_the_settle_fingerprint_is_stable_when_nothing_changes(
        self,
    ) -> None:
        self.mgr.create_run('run1', self.repo)
        impl = self.mgr.create_node_worktree('run1', 'impl-a')
        (Path(impl) / 'README.md').write_text('x\n', encoding='utf-8')
        self.assertEqual(
            self.mgr._tree_fingerprint(impl),
            self.mgr._tree_fingerprint(impl),
        )

    def test_the_settle_fingerprint_notices_an_untracked_file_growing(
        self,
    ) -> None:
        # A new source file is untracked until it is staged, and
        # porcelain shows only its name.
        self.mgr.create_run('run1', self.repo)
        impl = self.mgr.create_node_worktree('run1', 'impl-a')
        new = Path(impl) / 'fresh.py'
        new.write_text('a\n', encoding='utf-8')
        small = self.mgr._tree_fingerprint(impl)
        new.write_text('a\nb\nc\n', encoding='utf-8')
        self.assertNotEqual(small, self.mgr._tree_fingerprint(impl))

    def test_reseed_missing_worktree_raises(self) -> None:
        self.mgr.create_run('run1', self.repo)
        with self.assertRaises(click.ClickException):
            self.mgr.reseed_node_worktree('run1', 'nope', 'tests')

    def test_write_tracked_file_is_committed_at_nested_path(self) -> None:
        # A tracked plan artifact is written at a nested repo-relative
        # path (dirs created) and committed onto the node's branch.
        self.mgr.create_run('run1', self.repo)
        wt = self.mgr.create_node_worktree('run1', 'build')
        self.mgr.write_tracked_file(
            wt, 'docs/plans/tdd-race.md', '# Plan\nbody\n'
        )
        self.assertEqual(
            (Path(wt) / 'docs' / 'plans' / 'tdd-race.md').read_text(
                encoding='utf-8'
            ),
            '# Plan\nbody\n',
        )
        self.assertTrue(
            self.mgr.commit_node('run1', 'build', message='docs: plan')
        )
        tracked = _git(Path(wt), 'ls-files').split()
        self.assertIn('docs/plans/tdd-race.md', tracked)

    def test_write_tracked_file_rejects_unsafe_path(self) -> None:
        self.mgr.create_run('run1', self.repo)
        wt = self.mgr.create_node_worktree('run1', 'build')
        for bad in ('/etc/passwd', '../escape.md', 'docs/../../x', ''):
            with self.assertRaises(click.ClickException):
                self.mgr.write_tracked_file(wt, bad, 'x')

    def test_create_issue_argv_and_label_fallback(self) -> None:
        # A label the repo does not have makes `gh` refuse the WHOLE
        # call, which would lose the finding. Retry once without it.
        calls: list[list[str]] = []

        def run_publish(cmd):
            calls.append(cmd)
            if '--label' in cmd:
                raise click.ClickException('could not add label: finding')
            return 'https://github.com/org/proj/issues/7\n'

        self.mgr._run_publish = run_publish
        url = self.mgr.create_issue(
            'https://github.com/org/proj', title='t', body='b',
            labels=('finding',),
        )
        self.assertEqual(url, 'https://github.com/org/proj/issues/7')
        self.assertEqual(len(calls), 2, 'it did not retry without label')
        self.assertIn('--label', calls[0])
        self.assertNotIn('--label', calls[1])
        self.assertEqual(calls[1][:5],
                         ['gh', 'issue', 'create', '-R', 'org/proj'])

    def test_create_issue_applies_every_label(self) -> None:
        calls: list[list[str]] = []
        self.mgr._run_publish = lambda cmd: (calls.append(cmd), 'u')[1]
        self.mgr.create_issue(
            'https://github.com/org/proj', title='t', body='b',
            labels=('finding', 'security-high'),
        )
        argv = calls[0]
        given = [argv[i + 1] for i, a in enumerate(argv) if a == '--label']
        self.assertEqual(given, ['finding', 'security-high'])

    def test_create_issue_without_labels_does_not_retry(self) -> None:
        calls: list[list[str]] = []

        def boom(cmd):
            calls.append(cmd)
            raise click.ClickException('offline')

        self.mgr._run_publish = boom
        self.assertIsNone(self.mgr.create_issue(
            'https://github.com/org/proj', title='t', body='b'
        ))
        self.assertEqual(len(calls), 1)

    def _labels(self, existing: str, fail_create: bool = False):
        calls: list[list[str]] = []

        def run_publish(cmd):
            calls.append(cmd)
            if cmd[:3] == ['gh', 'label', 'list']:
                return existing
            if fail_create:
                raise click.ClickException('HTTP 403')
            return ''

        self.mgr._run_publish = run_publish
        ok = self.mgr.ensure_labels('https://github.com/org/proj', (
            ('security-high', 'd93f0b', 'High severity'),
            ('security-low', 'c5def5', 'Low severity'),
        ))
        return ok, calls

    def test_ensure_labels_creates_only_the_missing_ones(self) -> None:
        ok, calls = self._labels(
            '[{"name": "finding"}, {"name": "Security-High"}]'
        )
        self.assertTrue(ok)
        listing, *creates = calls
        self.assertEqual(
            listing[:5], ['gh', 'label', 'list', '-R', 'org/proj']
        )
        self.assertIn('--json', listing)
        self.assertEqual(len(creates), 1)
        self.assertEqual(
            creates[0][:6],
            ['gh', 'label', 'create', 'security-low', '-R', 'org/proj'],
        )
        self.assertIn('c5def5', creates[0])
        self.assertNotIn('--force', creates[0])

    def test_ensure_labels_reports_a_failed_create(self) -> None:
        ok, _calls = self._labels('[]', fail_create=True)
        self.assertFalse(ok)

    def test_ensure_labels_creates_nothing_when_it_cannot_list(self) -> None:
        for listing in ('not json', '{"name": "x"}', '[{"nom": "x"}]'):
            with self.subTest(listing=listing):
                ok, calls = self._labels(listing)
                self.assertFalse(ok)
                self.assertEqual(len(calls), 1)

    def test_issue_listing_includes_closed_and_reports_failure(
        self,
    ) -> None:
        # state=all matters: re-filing something a human already closed
        # is the one behaviour that would make the tracker worthless.
        seen: list[list[str]] = []
        listing = '[{"url": "u", "title": "t", "body": "b"}]'
        self.mgr._run_publish = lambda cmd: (seen.append(cmd), listing)[1]
        self.assertEqual(
            self.mgr.list_issues('https://github.com/org/proj'),
            [TrackedIssue(url='u', title='t', body='b')],
        )
        self.assertIn('--state', seen[0])
        self.assertIn('all', seen[0])

        def boom(cmd):
            raise click.ClickException('offline')

        self.mgr._run_publish = boom
        # None, not '' — unreadable must not read as "no issues".
        self.assertIsNone(
            self.mgr.list_issues('https://github.com/org/proj')
        )

    def test_read_tracked_file_round_trips(self) -> None:
        # The findings ledger is append-only and human-edited, so the
        # runner has to read what is already on the branch rather than
        # regenerate it.
        self.mgr.create_run('run1', self.repo)
        wt = self.mgr.create_node_worktree('run1', 'build')
        self.mgr.write_tracked_file(wt, 'docs/plans/x-findings.md', 'rows\n')
        self.assertEqual(
            self.mgr.read_tracked_file(wt, 'docs/plans/x-findings.md'),
            'rows\n',
        )

    def test_read_tracked_file_is_none_when_absent(self) -> None:
        # A first run has no ledger yet. That is the normal case, not an
        # error, and it must not fail a publish.
        self.mgr.create_run('run1', self.repo)
        wt = self.mgr.create_node_worktree('run1', 'build')
        self.assertIsNone(
            self.mgr.read_tracked_file(wt, 'docs/plans/never-written.md')
        )

    def test_read_tracked_file_rejects_unsafe_path(self) -> None:
        # Same guard as the write side: a hostile pipeline value
        # must not be able to read arbitrary host files either.
        self.mgr.create_run('run1', self.repo)
        wt = self.mgr.create_node_worktree('run1', 'build')
        for bad in ('/etc/passwd', '../escape.md', 'docs/../../x', ''):
            with self.subTest(path=bad), self.assertRaises(
                click.ClickException
            ):
                self.mgr.read_tracked_file(wt, bad)

    def test_isolated_writers_do_not_share_tree(self) -> None:
        self.mgr.create_run('run1', self.repo)
        a = self.mgr.create_node_worktree('run1', 'impl-a')
        b = self.mgr.create_node_worktree('run1', 'impl-b')
        (Path(a) / 'a.py').write_text('a', encoding='utf-8')
        self.mgr.commit_node('run1', 'impl-a', message='a')
        # b never saw a's uncommitted or committed file on its own tree.
        self.assertNotIn('a.py', _files(b))

    def test_judge_worktree(self) -> None:
        self.mgr.create_run('run1', self.repo)
        a = self.mgr.create_node_worktree('run1', 'impl-a')
        (Path(a) / 'a.py').write_text('a', encoding='utf-8')
        self.mgr.commit_node('run1', 'impl-a', message='a')
        b = self.mgr.create_node_worktree('run1', 'impl-b')
        (Path(b) / 'b.py').write_text('b', encoding='utf-8')
        self.mgr.commit_node('run1', 'impl-b', message='b')
        judge = self.mgr.create_judge_worktree(
            'run1', 'pick', ['impl-a', 'impl-b']
        )
        self.assertIn('a.py', _files(Path(judge) / 'impl-a'))
        self.assertIn('b.py', _files(Path(judge) / 'impl-b'))

    def test_alias_node_branch_lets_writer_seed_from_judge(self) -> None:
        # A judge publishes no branch of its own; aliasing its node
        # branch to the selected winner lets a downstream writer cut its
        # worktree from the judge node.
        self.mgr.create_run('run1', self.repo)
        a = self.mgr.create_node_worktree('run1', 'impl-a')
        (Path(a) / 'net.py').write_text('winner\n', encoding='utf-8')
        self.mgr.commit_node('run1', 'impl-a', message='impl')
        alias = self.mgr.alias_node_branch('run1', 'pick', 'impl-a')
        self.assertEqual(alias, 'pl/run1/pick')
        rf = self.mgr.create_node_worktree(
            'run1', 'refactor', from_node='pick'
        )
        self.assertEqual(
            (Path(rf) / 'net.py').read_text(encoding='utf-8'), 'winner\n'
        )
        self.assertEqual(_head(rf), 'pl/run1/refactor')

    def test_alias_missing_run_raises(self) -> None:
        with self.assertRaises(click.ClickException):
            self.mgr.alias_node_branch('nope', 'pick', 'impl-a')

    def test_merge_node_into(self) -> None:
        self.mgr.create_run('run1', self.repo)
        a = self.mgr.create_node_worktree('run1', 'a')
        (Path(a) / 'a.py').write_text('a', encoding='utf-8')
        self.mgr.commit_node('run1', 'a', message='a')
        b = self.mgr.create_node_worktree('run1', 'b')
        (Path(b) / 'b.py').write_text('b', encoding='utf-8')
        self.mgr.commit_node('run1', 'b', message='b')
        self.mgr.merge_node_into(
            'run1', source_node='a', target_node='b', message='merge a'
        )
        self.assertIn('a.py', _files(b))
        self.assertIn('b.py', _files(b))

    def test_publish_node_local(self) -> None:
        remote = self.tmp / 'remote.git'
        subprocess.run(
            ['git', 'init', '--bare', '-b', 'main', str(remote)],
            check=True,
            capture_output=True,
        )
        self.mgr.create_run('run1', self.repo)
        wt = self.mgr.create_node_worktree('run1', 'build')
        (Path(wt) / 'n.py').write_text('n', encoding='utf-8')
        self.mgr.commit_node('run1', 'build', message='n')
        out = self.mgr.publish_node(
            'run1', 'build', str(remote), title='t', body='b', open_pr=False
        )
        self.assertIn('pipeline/run1', out)
        branches = _git(remote, 'branch', '--list')
        self.assertIn('pipeline/run1', branches)

    def test_dispose_run(self) -> None:
        self.mgr.create_run('run1', self.repo)
        self.mgr.create_node_worktree('run1', 'build')
        rdir = self.mgr.run_dir('run1')
        self.assertTrue(Path(rdir).is_dir())
        self.mgr.dispose_run('run1')
        self.assertFalse(Path(rdir).exists())

    def test_invalid_run_id_rejected(self) -> None:
        with self.assertRaises(click.ClickException):
            self.mgr.create_run('bad id!', self.repo)

    def test_node_without_run_errors(self) -> None:
        with self.assertRaises(click.ClickException):
            self.mgr.create_node_worktree('nope', 'build')


def _is_ancestor(repo: str, ancestor: str, descendant: str) -> bool:
    """Whether *ancestor* is reachable from *descendant* in *repo*."""
    proc = subprocess.run(
        ['git', '-C', repo, 'merge-base', '--is-ancestor',
         ancestor, descendant],
        capture_output=True,
        text=True,
    )
    return proc.returncode == 0


class TestAnAgentsRewriteNeverRewritesTheHub(unittest.TestCase):
    """An agent that amends, rebases or squashes commits the launcher
    already pushed made the next push non-fast-forward, and the stage
    died after its work was done (#32). The hub branch now only moves
    forward: a rewrite is recorded as a merge holding the agent's tree.
    """

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix='wt-rw-'))
        src = self.tmp / 'src'
        _init_repo(src)
        self.mgr = WorktreeManager(
            canonical_root=str(self.tmp / 'canon'),
            worktree_root=str(self.tmp / 'wt'),
            default_branch='main',
        )
        self.mgr.create_run('run1', str(src))
        self.wt = Path(self.mgr.create_node_worktree('run1', 'build'))
        self.hub = os.path.join(self.mgr.run_dir('run1'), 'repo')

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _salvage(self) -> str:
        """The launcher commits and pushes the agent's partial work."""
        (self.wt / 'impl.py').write_text('partial\n', encoding='utf-8')
        self.mgr.commit_node('run1', 'build', message='salvage')
        tip = self.mgr.hub_branch_tip('run1', 'build')
        assert tip is not None
        return tip

    def _agent(self, *args: str) -> None:
        _git(self.wt, '-c', 'user.name=agent', '-c', 'user.email=a@x',
             *args)

    def _amend(self) -> str:
        """The agent amends the salvage commit, as seen live."""
        (self.wt / 'impl.py').write_text('finished\n', encoding='utf-8')
        self._agent('add', '-A')
        self._agent('commit', '--amend', '-m', 'implement it')
        return _git(self.wt, 'rev-parse', 'HEAD').strip()

    def _commit_node(self) -> tuple[bool, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            moved = self.mgr.commit_node('run1', 'build', message='m')
        return moved, out.getvalue()

    def test_an_amended_commit_reaches_the_hub(self) -> None:
        self._salvage()
        amended = self._amend()
        moved, _said = self._commit_node()
        self.assertTrue(moved)
        tip = self.mgr.hub_branch_tip('run1', 'build')
        assert tip is not None
        self.assertEqual(
            _git(Path(self.hub), 'rev-parse', f'{tip}^{{tree}}'),
            _git(self.wt, 'rev-parse', f'{amended}^{{tree}}'),
        )

    def test_the_hub_only_moves_forward(self) -> None:
        salvage = self._salvage()
        amended = self._amend()
        self._commit_node()
        tip = self.mgr.hub_branch_tip('run1', 'build')
        assert tip is not None
        # Nothing is discarded: both histories are still reachable.
        self.assertTrue(_is_ancestor(self.hub, salvage, tip))
        self.assertTrue(_is_ancestor(self.hub, amended, tip))

    def test_the_merge_is_announced(self) -> None:
        salvage = self._salvage()
        self._amend()
        _moved, said = self._commit_node()
        self.assertIn('build', said)
        self.assertIn(salvage[:12], said)

    def test_the_merge_is_made_by_the_launcher(self) -> None:
        # The clone may carry no git identity of its own.
        self._salvage()
        self._amend()
        self._commit_node()
        tip = self.mgr.hub_branch_tip('run1', 'build')
        assert tip is not None
        self.assertEqual(
            _git(Path(self.hub), 'log', '-1', '--format=%an', tip).strip(),
            'pipeline-orchestrator',
        )

    def test_an_ordinary_push_announces_nothing(self) -> None:
        self._salvage()
        (self.wt / 'more.py').write_text('x\n', encoding='utf-8')
        moved, said = self._commit_node()
        self.assertTrue(moved)
        self.assertEqual(said, '')

    def test_an_ordinary_push_makes_no_merge(self) -> None:
        self._salvage()
        (self.wt / 'more.py').write_text('x\n', encoding='utf-8')
        self._commit_node()
        tip = self.mgr.hub_branch_tip('run1', 'build')
        assert tip is not None
        parents = _git(Path(self.hub), 'log', '-1', '--format=%P', tip)
        self.assertEqual(len(parents.split()), 1)

    def test_a_clone_behind_the_hub_is_refused(self) -> None:
        # A merge would silently undo work already on the hub.
        self._salvage()
        (self.wt / 'more.py').write_text('x\n', encoding='utf-8')
        self._commit_node()
        tip = self.mgr.hub_branch_tip('run1', 'build')
        assert tip is not None
        self._agent('reset', '--hard', 'HEAD~1')
        behind = _git(self.wt, 'rev-parse', 'HEAD').strip()
        with self.assertRaises(click.ClickException) as caught:
            self.mgr.commit_node('run1', 'build', message='m')
        message = caught.exception.format_message()
        self.assertIn(tip[:12], message)
        self.assertIn(behind[:12], message)
        self.assertEqual(self.mgr.hub_branch_tip('run1', 'build'), tip)


class TestRetainingLosingBranches(unittest.TestCase):
    """Real-git checks for the archive of a non-selected implementation.

    Only the winner publishes, so the loser's branch lives on the run
    hub and dies with it at teardown. These exercise the actual git
    bundle, not a fake.
    """

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix='wt-keep-'))
        self.src = self.tmp / 'src'
        _init_repo(self.src)
        self.mgr = WorktreeManager(
            canonical_root=str(self.tmp / 'canon'),
            worktree_root=str(self.tmp / 'wt'),
            default_branch='main',
        )
        self.mgr.create_run('run1', str(self.src))

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _writer(self, node: str, filename: str) -> None:
        wt = Path(self.mgr.create_node_worktree('run1', node))
        (wt / filename).write_text('work\n', encoding='utf-8')
        self.mgr.commit_node(
            'run1', node, message=f'{node}: implement',
            author=f'{node} <{node}@pipeline.local>',
        )

    def test_a_losing_branch_is_bundled(self) -> None:
        self._writer('impl-a', 'a.py')
        path = self.mgr.retain_node_bundle('run1', 'impl-a', against='main')
        self.assertIsNotNone(path)
        self.assertTrue(Path(path).is_file())

    def test_the_bundle_lives_outside_the_worktree_root(self) -> None:
        # Everything the launcher deletes goes through
        # _remove_under_root, which refuses anything outside
        # worktree_root — an archive inside it could be swept away.
        self._writer('impl-a', 'a.py')
        path = self.mgr.retain_node_bundle('run1', 'impl-a', against='main')
        root = str((self.tmp / 'wt').resolve())
        self.assertFalse(str(Path(path).resolve()).startswith(root + os.sep))

    def test_the_bundle_survives_disposing_the_run(self) -> None:
        self._writer('impl-a', 'a.py')
        path = self.mgr.retain_node_bundle('run1', 'impl-a', against='main')
        self.mgr.dispose_run('run1')
        self.assertTrue(Path(path).is_file())

    def test_the_bundle_restores_the_losing_work(self) -> None:
        # The whole point: a diff against the winner, later, from this.
        self._writer('impl-a', 'a.py')
        path = self.mgr.retain_node_bundle('run1', 'impl-a', against='main')
        dst = self.tmp / 'restored'
        _git(self.tmp, 'clone', '-q', str(self.src), str(dst))
        _git(dst, 'fetch', path, 'refs/heads/pl/run1/impl-a:refs/heads/loser')
        shown = _git(dst, 'show', '--name-only', '--format=', 'loser')
        self.assertIn('a.py', shown)

    def test_a_branch_with_nothing_new_is_not_archived(self) -> None:
        # git refuses an empty bundle; a writer that committed nothing
        # beyond the base does not deserve a file.
        self.mgr.create_node_worktree('run1', 'idle')
        self.assertIsNone(
            self.mgr.retain_node_bundle('run1', 'idle', against='main')
        )

    def test_a_missing_branch_raises_rather_than_lying(self) -> None:
        with self.assertRaises(click.ClickException):
            self.mgr.retain_node_bundle('run1', 'ghost', against='main')


if __name__ == '__main__':
    unittest.main()
