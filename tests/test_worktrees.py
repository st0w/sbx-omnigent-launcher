"""Unit + local-git tests for :mod:`sbx_omnigent.worktrees`.

Pure helpers and the ``WorktreeManager`` lifecycle. Git integration
runs against a throwaway LOCAL upstream (no network); publish is checked
with an injected command recorder (no real ``git push`` / ``gh``). Run:

    .venv/bin/python -m unittest discover -s tests
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest

import click

from sbx_omnigent.github_commands import (
    github_slug,
    pr_create_command,
    pr_number,
)
from sbx_omnigent.mirrors import repo_key, repo_name
from sbx_omnigent.publish_auth import _TOKEN_HELPER
from sbx_omnigent.safe_names import validate_name
from sbx_omnigent.worktrees import WorktreeManager

_GIT_ENV = {
    **os.environ,
    'GIT_AUTHOR_NAME': 't',
    'GIT_AUTHOR_EMAIL': 't@t',
    'GIT_COMMITTER_NAME': 't',
    'GIT_COMMITTER_EMAIL': 't@t',
}


def _git(cwd: str, *args: str) -> str:
    proc = subprocess.run(
        ['git', '-C', cwd, *args],
        check=True,
        capture_output=True,
        text=True,
        env=_GIT_ENV,
    )
    return proc.stdout


def _make_upstream(parent: str) -> str:
    """Create a local ``main`` repo with a README (push target)."""
    up = os.path.join(parent, 'upstream')
    os.makedirs(up)
    _git(up, 'init', '-q')
    _git(up, 'symbolic-ref', 'HEAD', 'refs/heads/main')
    with open(os.path.join(up, 'README.txt'), 'w', encoding='utf-8') as fh:
        fh.write('upstream main\n')
    _git(up, 'add', '-A')
    _git(up, 'commit', '-qm', 'init')
    return up


class TestPureHelpers(unittest.TestCase):
    def test_validate_name_ok(self) -> None:
        self.assertEqual(
            validate_name('swarm-a.1_x', 'swarm id'), 'swarm-a.1_x'
        )

    def test_validate_name_rejects_separators(self) -> None:
        for bad in ('a/b', '..', '.', 'a b', 'a$b', ''):
            with self.assertRaises(click.ClickException):
                validate_name(bad, 'swarm id')

    def test_repo_name(self) -> None:
        self.assertEqual(repo_name('https://github.com/org/repo.git'), 'repo')
        self.assertEqual(repo_name('git@github.com:org/repo'), 'repo')

    def test_github_slug_forms(self) -> None:
        for url in (
            'https://github.com/org/repo.git',
            'https://github.com/org/repo',
            'git@github.com:org/repo.git',
            'ssh://git@github.com/org/repo.git',
        ):
            self.assertEqual(github_slug(url), 'org/repo')

    def test_github_slug_rejects_bad(self) -> None:
        for bad in ('not-a-url', 'https://github.com/orgonly'):
            with self.assertRaises(click.ClickException):
                github_slug(bad)

    def test_pr_command_draft_and_ready(self) -> None:
        draft = pr_create_command(
            'org/repo',
            head='task/x',
            base='main',
            title='T',
            body='B',
            draft=True,
        )
        self.assertEqual(draft[:3], ['gh', 'pr', 'create'])
        self.assertIn('--draft', draft)
        self.assertEqual(draft[draft.index('-R') + 1], 'org/repo')
        ready = pr_create_command(
            'org/repo',
            head='task/x',
            base='main',
            title='T',
            body='B',
            draft=False,
        )
        self.assertNotIn('--draft', ready)


def _inodes(repo: str) -> set[tuple[int, int]]:
    """:returns: The device and inode of each object file in *repo*."""
    git_dir = os.path.join(repo, '.git')
    top = os.path.join(git_dir if os.path.isdir(git_dir) else repo, 'objects')
    found = set()
    for folder, _dirs, files in os.walk(top):
        for name in files:
            info = os.stat(os.path.join(folder, name))
            found.add((info.st_dev, info.st_ino))
    return found


class TestWorktreeLifecycle(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix='wt-life-')
        self.up = _make_upstream(self.tmp)
        self.mgr = WorktreeManager(
            canonical_root=os.path.join(self.tmp, 'repos'),
            worktree_root=os.path.join(self.tmp, 'worktrees'),
            default_branch='main',
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_ensure_canonical_clone_then_refresh(self) -> None:
        path = self.mgr.ensure_canonical(self.up)
        self.assertTrue(os.path.isdir(path))
        branches = _git(path, 'branch', '--list', 'main')
        self.assertIn('main', branches)
        # Second call refreshes (fetch) without error.
        self.assertEqual(self.mgr.ensure_canonical(self.up), path)

    def test_a_local_mirror_is_cloned_through_the_transport(self) -> None:
        # A plain local clone hardlinks the source's objects, and git
        # refuses one owned by another user, as a project's checkout is
        # for a runner of its own user. Through the transport the mirror
        # holds its own copy: not one object file is the source's.
        path = self.mgr.ensure_canonical(self.up)
        self.assertEqual(_inodes(path) & _inodes(self.up), set())

    def test_create_swarm_worktree(self) -> None:
        wt = self.mgr.create_swarm_worktree('swarm-a', self.up)
        self.assertTrue(os.path.isdir(wt))
        head = _git(wt, 'rev-parse', '--abbrev-ref', 'HEAD').strip()
        self.assertEqual(head, 'task/swarm-a')
        self.assertTrue(os.path.isfile(os.path.join(wt, 'README.txt')))

    def test_create_swarm_worktree_rejects_duplicate(self) -> None:
        self.mgr.create_swarm_worktree('swarm-a', self.up)
        with self.assertRaises(click.ClickException):
            self.mgr.create_swarm_worktree('swarm-a', self.up)

    def test_commit_worktree_commits_dirty_tree(self) -> None:
        wt = self.mgr.create_swarm_worktree('swarm-c', self.up)
        with open(os.path.join(wt, 'app.txt'), 'w', encoding='utf-8') as fh:
            fh.write('coder change\n')
        made = self.mgr.commit_worktree(
            'swarm-c',
            message='add app',
            author='swarm coder <coder@swarm.local>',
        )
        self.assertTrue(made)
        # The commit landed on the task branch with the coder as AUTHOR.
        log = _git(wt, 'log', '-1', '--pretty=%an <%ae>%n%s')
        self.assertIn('coder@swarm.local', log)
        self.assertIn('add app', log)
        self.assertEqual(_git(wt, 'status', '--porcelain').strip(), '')

    def test_commit_worktree_leaves_out_git_s_probe_folder(self) -> None:
        # The swarm CLI's worktrees are mounted into VMs the same way.
        wt = self.mgr.create_swarm_worktree('swarm-e', self.up)
        probe = os.path.join(wt, 'mtime-test-THhvhu', 'new-dir')
        os.makedirs(probe)
        with open(os.path.join(probe, 'new'), 'w', encoding='utf-8'):
            pass
        self.assertFalse(
            self.mgr.commit_worktree('swarm-e', message='nothing')
        )

    def test_commit_worktree_clean_tree_is_noop(self) -> None:
        self.mgr.create_swarm_worktree('swarm-d', self.up)
        self.assertFalse(
            self.mgr.commit_worktree('swarm-d', message='nothing')
        )

    def test_commit_worktree_missing_worktree_raises(self) -> None:
        with self.assertRaises(click.ClickException):
            self.mgr.commit_worktree('no-such', message='x')

    def test_dispose_swarm(self) -> None:
        wt = self.mgr.create_swarm_worktree('swarm-b', self.up)
        self.mgr.dispose_swarm('swarm-b')
        self.assertFalse(os.path.exists(wt))


class TestTheRepositoryKey(unittest.TestCase):
    """The mirror and the build cache were keyed by the repository's
    name alone, so ``org-a/app`` and ``org-b/app`` shared both: a run
    for one was cut from the other's mirror, and published that
    history to the repository it was meant for."""

    def test_same_named_repositories_get_different_keys(self) -> None:
        self.assertNotEqual(
            repo_key('https://github.com/org-a/app.git'),
            repo_key('https://github.com/org-b/app.git'),
        )
        self.assertNotEqual(repo_key('/a/app'), repo_key('/b/app'))

    def test_spellings_of_one_repository_share_a_key(self) -> None:
        for url in (
            'https://github.com/org/app',
            'https://github.com/org/app/',
            'https://github.com/org/app.git',
        ):
            with self.subTest(url=url):
                self.assertEqual(
                    repo_key(url), repo_key('https://github.com/org/app.git')
                )

    def test_a_relative_path_keys_as_its_absolute_one(self) -> None:
        self.assertEqual(
            repo_key('./proj'), repo_key(os.path.abspath('proj'))
        )

    def test_it_is_readable_and_a_safe_name(self) -> None:
        key = repo_key('git@github.com:org/app.git')
        self.assertRegex(key, r'^app-[0-9a-f]{12}$')
        self.assertEqual(validate_name(key, 'repo key'), key)


class TestTheMirrorIsTheRightRepository(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix='wt-key-')
        # Two different repositories, both named "upstream".
        self.a = _make_upstream(os.path.join(self.tmp, 'a'))
        self.b = _make_upstream(os.path.join(self.tmp, 'b'))
        with open(os.path.join(self.b, 'only-in-b'), 'w') as fh:
            fh.write('b\n')
        _git(self.b, 'add', '-A')
        _git(self.b, 'commit', '-qm', 'b')
        self.mgr = WorktreeManager(
            canonical_root=os.path.join(self.tmp, 'repos'),
            worktree_root=os.path.join(self.tmp, 'worktrees'),
            default_branch='main',
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_same_named_repositories_get_their_own_mirrors(self) -> None:
        mirror_a = self.mgr.ensure_canonical(self.a)
        mirror_b = self.mgr.ensure_canonical(self.b)
        self.assertNotEqual(mirror_a, mirror_b)
        self.assertEqual(
            _git(mirror_b, 'rev-parse', 'main'),
            _git(self.b, 'rev-parse', 'main'),
        )

    def test_a_mirror_of_another_repository_is_refused(self) -> None:
        mirror_a = self.mgr.ensure_canonical(self.a)
        # As if a's mirror sat where b's belongs.
        shutil.copytree(mirror_a, self.mgr.canonical_path(self.b))
        with self.assertRaises(click.ClickException) as caught:
            self.mgr.ensure_canonical(self.b)
        self.assertIn('not', caught.exception.format_message())
        self.assertIn(self.b, caught.exception.format_message())

    def test_the_refusal_never_prints_a_token(self) -> None:
        mirror_a = self.mgr.ensure_canonical(self.a)
        planted = self.mgr.canonical_path(self.b)
        shutil.copytree(mirror_a, planted)
        _git(
            planted, 'config', 'remote.origin.url',
            'https://s3cr3t@github.com/org/upstream.git',
        )
        with self.assertRaises(click.ClickException) as caught:
            self.mgr.ensure_canonical(self.b)
        message = caught.exception.format_message()
        self.assertNotIn('s3cr3t', message)
        self.assertIn('***@github.com', message)

    def test_another_spelling_reuses_the_mirror(self) -> None:
        mirror = self.mgr.ensure_canonical(self.a)
        self.assertEqual(
            self.mgr.ensure_canonical(self.a + os.sep), mirror
        )


class TestPublishRecorded(unittest.TestCase):
    """Publish sequence via an injected recorder (no push / gh)."""

    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix='wt-pub-')
        self.wt_root = os.path.join(self.tmp, 'worktrees')
        os.makedirs(os.path.join(self.wt_root, 'swarm-a'))
        self.calls: list[list[str]] = []

        def rec(cmd: list[str], *, cwd: str | None = None) -> str:
            self.calls.append(cmd)
            return 'https://github.com/org/repo/pull/7\n'

        self.mgr = WorktreeManager(
            canonical_root=os.path.join(self.tmp, 'repos'),
            worktree_root=self.wt_root,
            default_branch='main',
            run=rec,
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_publish_pushes_task_branch_then_opens_draft(self) -> None:
        url = self.mgr.publish_swarm(
            'swarm-a',
            'https://github.com/org/repo.git',
            title='Add feature',
            body='why + how',
        )
        self.assertEqual(url, 'https://github.com/org/repo/pull/7')
        self.assertEqual(len(self.calls), 2)

        push = self.calls[0]
        self.assertEqual(push[:2], ['git', '-C'])
        self.assertIn('push', push)
        self.assertIn('https://github.com/org/repo.git', push)
        # Explicit src:dst — only the task branch moves, never base.
        self.assertIn('task/swarm-a:task/swarm-a', push)

        gh = self.calls[1]
        self.assertEqual(gh[:3], ['gh', 'pr', 'create'])
        self.assertIn('--draft', gh)
        self.assertEqual(gh[gh.index('-R') + 1], 'org/repo')
        self.assertEqual(gh[gh.index('--head') + 1], 'task/swarm-a')
        self.assertEqual(gh[gh.index('--base') + 1], 'main')

    def test_publish_local_mode_pushes_only_no_gh(self) -> None:
        result = self.mgr.publish_swarm(
            'swarm-a',
            '/path/to/local/repo',
            title='ignored in local mode',
            body='',
            open_pr=False,
        )
        # Exactly one command: the branch push. No gh, no slug parse.
        self.assertEqual(len(self.calls), 1)
        push = self.calls[0]
        self.assertIn('push', push)
        self.assertIn('/path/to/local/repo', push)
        self.assertIn('task/swarm-a:task/swarm-a', push)
        # Human-readable summary naming the branch + target, not a URL.
        self.assertIn('task/swarm-a', result)
        self.assertIn('/path/to/local/repo', result)

    def test_publish_missing_worktree_fails(self) -> None:
        with self.assertRaises(click.ClickException):
            self.mgr.publish_swarm(
                'no-such',
                'https://github.com/org/repo.git',
                title='T',
                body='B',
            )



class TestPublishIdentity(unittest.TestCase):
    """The publish token is scoped to the publish subprocess only."""

    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix='wt-tok-')
        self.wt_root = os.path.join(self.tmp, 'worktrees')
        os.makedirs(os.path.join(self.wt_root, 'swarm-a'))
        os.makedirs(os.path.join(self.wt_root, 'r1', 'repo'))
        #: (argv, env) for every command the manager ran.
        self.calls: list[tuple[list[str], dict | None]] = []

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _mgr(self, token=None, fail=None) -> WorktreeManager:
        def rec(cmd, *, cwd=None, env=None):
            self.calls.append((cmd, env))
            if fail is not None:
                raise click.ClickException(fail)
            return 'https://github.com/org/repo/pull/7\n'

        return WorktreeManager(
            canonical_root=os.path.join(self.tmp, 'repos'),
            worktree_root=self.wt_root,
            default_branch='main',
            run=rec,
            publish_token=token,
        )

    def _publish(self, mgr):
        return mgr.publish_swarm(
            'swarm-a',
            'https://github.com/org/repo.git',
            title='T',
            body='B',
        )

    def test_no_token_inherits_the_parent_environment(self) -> None:
        self._publish(self._mgr())
        self.assertEqual(len(self.calls), 2)  # push + gh
        # env=None means "inherit" — behavior is unchanged for hosts
        # that publish on their own credentials.
        self.assertTrue(all(env is None for _c, env in self.calls))

    def test_token_reaches_both_publish_commands(self) -> None:
        self._publish(self._mgr(token='tok-secret'))
        self.assertEqual(len(self.calls), 2)
        for cmd, env in self.calls:
            self.assertEqual(env['GH_TOKEN'], 'tok-secret')
            # …and NEVER on the command line, where ps would see it.
            self.assertNotIn('tok-secret', ' '.join(cmd))

    def test_a_tokens_push_asks_only_the_token_helper(self) -> None:
        # git never reads GH_TOKEN itself; without the helper the push
        # found no credential on a host with none of its own.
        self._publish(self._mgr(token='tok-secret'))
        push, pr = (cmd for cmd, _env in self.calls)
        self.assertEqual(push[:5], ['git', *_TOKEN_HELPER])
        self.assertEqual(pr[0], 'gh')
        self.assertNotIn('credential.helper=', ' '.join(pr))

    def test_no_token_leaves_the_push_as_it_was(self) -> None:
        self._publish(self._mgr())
        self.assertNotIn('-c', self.calls[0][0][:3])

    def test_token_env_keeps_the_rest_of_environ(self) -> None:
        self._publish(self._mgr(token='tok-secret'))
        _cmd, env = self.calls[0]
        for key in os.environ:
            self.assertIn(key, env)

    def test_failure_message_redacts_the_token(self) -> None:
        mgr = self._mgr(
            token='tok-secret', fail='fatal: bad creds tok-secret'
        )
        with self.assertRaises(click.ClickException) as ctx:
            self._publish(mgr)
        self.assertNotIn('tok-secret', str(ctx.exception))
        self.assertIn('***', str(ctx.exception))

    def test_pipeline_publish_node_is_scoped_too(self) -> None:
        mgr = self._mgr(token='tok-secret')
        mgr.publish_node(
            'r1',
            'refactor',
            'https://github.com/org/repo.git',
            title='T',
            body='B',
            remote_branch='pipeline/r1-m0',
        )
        self.assertEqual(len(self.calls), 2)
        for cmd, env in self.calls:
            self.assertEqual(env['GH_TOKEN'], 'tok-secret')
            self.assertNotIn('tok-secret', ' '.join(cmd))


class TestPublishTokenIsReadLate(unittest.TestCase):
    """
    Publish is the LAST thing a run does, hours after it started.

    A token captured at startup and held in memory can be rotated or
    expired by then, and the runner used to present exactly that: the
    whole campaign passed, then the push was refused with "Invalid
    username or token".
    """

    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix='wt-late-')
        self.wt_root = os.path.join(self.tmp, 'worktrees')
        os.makedirs(os.path.join(self.wt_root, 'swarm-a'))
        #: (argv, env) for every command run.
        self.calls: list[tuple[list[str], dict | None]] = []
        #: Tokens the provider handed out, in order.
        self.handed: list[str | None] = []

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _mgr(self, provider, fail_first: str | None = None):
        def rec(cmd, *, cwd=None, env=None):
            self.calls.append((cmd, env))
            if fail_first is not None and len(self.calls) == 1:
                raise click.ClickException(fail_first)
            return 'https://github.com/org/repo/pull/7\n'

        def wrapped() -> str | None:
            token = provider()
            self.handed.append(token)
            return token

        return WorktreeManager(
            canonical_root=os.path.join(self.tmp, 'repos'),
            worktree_root=self.wt_root,
            default_branch='main',
            run=rec,
            publish_token=wrapped,
        )

    def _publish(self, mgr):
        return mgr.publish_swarm(
            'swarm-a',
            'https://github.com/org/repo.git',
            title='T',
            body='B',
        )

    def test_the_provider_is_not_called_before_publish(self) -> None:
        # The whole point: construction must not capture the value.
        self._mgr(lambda: 'tok-a')
        self.assertEqual(self.handed, [])

    def test_the_provider_supplies_the_token_at_publish(self) -> None:
        self._publish(self._mgr(lambda: 'tok-a'))
        self.assertEqual(self.handed, ['tok-a'])
        for _cmd, env in self.calls:
            self.assertEqual(env['GH_TOKEN'], 'tok-a')

    def test_a_plain_string_still_works(self) -> None:
        # Backward compatible: callers passing a resolved token, and
        # every existing test, are unaffected.
        mgr = WorktreeManager(
            canonical_root=os.path.join(self.tmp, 'repos'),
            worktree_root=self.wt_root,
            default_branch='main',
            run=lambda cmd, *, cwd=None, env=None: (
                self.calls.append((cmd, env)) or 'url\n'
            ),
            publish_token='tok-plain',
        )
        self._publish(mgr)
        self.assertEqual(self.calls[0][1]['GH_TOKEN'], 'tok-plain')

    def test_a_rejected_token_is_re_read_and_retried_once(self) -> None:
        # The observed failure, end to end: the process holds the
        # pre-rotation token, the store holds the new one.
        tokens = iter(['stale', 'rotated'])
        mgr = self._mgr(
            lambda: next(tokens),
            fail_first='fatal: Authentication failed for https://…',
        )
        self._publish(mgr)
        self.assertEqual(self.handed, ['stale', 'rotated'])
        # push retried with the NEW token, then the PR opened with it.
        self.assertEqual(
            [env['GH_TOKEN'] for _c, env in self.calls],
            ['stale', 'rotated', 'rotated'],
        )

    def test_a_repository_failure_is_not_retried(self) -> None:
        tokens = iter(['tok-a', 'tok-b'])
        mgr = self._mgr(
            lambda: next(tokens),
            fail_first='error: failed to push some refs',
        )
        with self.assertRaises(click.ClickException):
            self._publish(mgr)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.handed, ['tok-a'])

    def test_an_unchanged_token_is_not_retried_and_says_why(self) -> None:
        # The store holds the same value, so the token really is
        # expired or unauthorised — retrying would just fail twice.
        mgr = self._mgr(
            lambda: 'same',
            fail_first='remote: Invalid username or token.',
        )
        with self.assertRaises(click.ClickException) as ctx:
            self._publish(mgr)
        self.assertEqual(len(self.calls), 1)
        self.assertIn('still holds the same value', str(ctx.exception))

    def test_a_failing_re_read_reports_the_original_rejection(self) -> None:
        def boom() -> str | None:
            if self.handed:
                raise RuntimeError('keychain locked')
            return 'stale'

        mgr = self._mgr(boom, fail_first='fatal: Authentication failed')
        with self.assertRaises(click.ClickException) as ctx:
            self._publish(mgr)
        message = str(ctx.exception)
        self.assertIn('Authentication failed', message)
        self.assertIn('keychain locked', message)

    def test_the_retry_redacts_the_new_token_too(self) -> None:
        tokens = iter(['stale', 'rotated'])

        def rec(cmd, *, cwd=None, env=None):
            self.calls.append((cmd, env))
            raise click.ClickException(
                'fatal: Authentication failed for rotated'
                if len(self.calls) > 1
                else 'fatal: Authentication failed for stale'
            )

        mgr = WorktreeManager(
            canonical_root=os.path.join(self.tmp, 'repos'),
            worktree_root=self.wt_root,
            default_branch='main',
            run=rec,
            publish_token=lambda: next(tokens),
        )
        with self.assertRaises(click.ClickException) as ctx:
            self._publish(mgr)
        self.assertNotIn('rotated', str(ctx.exception))
        self.assertIn('***', str(ctx.exception))


class TestDisposeNodeWorktrees(unittest.TestCase):
    """Reclaiming a chunk's clones: named only, never by prefix."""

    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix='wt-reclaim-')
        self.wt_root = os.path.join(self.tmp, 'worktrees')
        self.nodes = os.path.join(self.wt_root, 'r1', 'nodes')
        os.makedirs(self.nodes)
        self.mgr = WorktreeManager(
            canonical_root=os.path.join(self.tmp, 'repos'),
            worktree_root=self.wt_root,
            default_branch='main',
            run=lambda cmd, **kw: '',
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _node(self, name: str) -> str:
        path = os.path.join(self.nodes, name)
        os.makedirs(path, exist_ok=True)
        with open(os.path.join(path, 'f.txt'), 'w') as fh:
            fh.write('x')
        return path

    def test_removes_only_the_named_clones(self) -> None:
        self._node('m0-build')
        keep = self._node('m1-build')
        self.assertEqual(
            self.mgr.dispose_node_worktrees('r1', ['m0-build']), 1
        )
        self.assertFalse(os.path.isdir(os.path.join(self.nodes, 'm0-build')))
        self.assertTrue(os.path.isdir(keep))

    def test_never_sweeps_by_prefix(self) -> None:
        # Chunk ids 'core' and 'core-extra' share a prefix; a prefix
        # sweep would delete a LATER chunk's live worktrees.
        self._node('core-build')
        live = self._node('core-extra-build')
        self.mgr.dispose_node_worktrees('r1', ['core-build'])
        self.assertTrue(os.path.isdir(live))

    def test_missing_names_are_skipped_not_fatal(self) -> None:
        self._node('m0-build')
        freed = self.mgr.dispose_node_worktrees(
            'r1', ['m0-build', 'never-existed', 'm0-build-verify']
        )
        self.assertEqual(freed, 1)

    def test_an_unsafe_name_is_refused(self) -> None:
        with self.assertRaises(click.ClickException):
            self.mgr.dispose_node_worktrees('r1', ['../../etc'])

    def test_a_run_with_no_nodes_dir_is_a_noop(self) -> None:
        self.assertEqual(
            self.mgr.dispose_node_worktrees('never-ran', ['x']), 0
        )


class TestRunState(unittest.TestCase):
    """Run bookkeeping: written atomically, never fails a run."""

    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix='wt-state-')
        self.mgr = WorktreeManager(
            canonical_root=os.path.join(self.tmp, 'repos'),
            worktree_root=os.path.join(self.tmp, 'worktrees'),
            default_branch='main',
            run=lambda cmd, **kw: '',
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_round_trip(self) -> None:
        payload = {'version': 1, 'nodes': {'build': {'branch': 'pl/r1/build'}}}
        self.assertTrue(self.mgr.write_run_state('r1', payload))
        self.assertEqual(self.mgr.read_run_state('r1'), payload)

    def test_state_lives_beside_the_hub_not_inside_the_repo(self) -> None:
        # It is orchestrator bookkeeping: no node may commit it and no
        # agent may see it.
        self.mgr.write_run_state('r1', {'version': 1})
        path = self.mgr.run_state_path('r1')
        self.assertTrue(path.startswith(self.mgr.run_dir('r1')))
        self.assertNotIn(os.sep + 'repo' + os.sep, path)

    def test_rewrite_replaces_cleanly(self) -> None:
        self.mgr.write_run_state('r1', {'version': 1, 'n': 1})
        self.mgr.write_run_state('r1', {'version': 1, 'n': 2})
        self.assertEqual(self.mgr.read_run_state('r1')['n'], 2)
        # The temp file used for the atomic swap is never left behind.
        leftovers = [
            f for f in os.listdir(self.mgr.run_dir('r1'))
            if f.endswith('.tmp')
        ]
        self.assertEqual(leftovers, [])

    def test_missing_state_reads_as_none(self) -> None:
        self.assertIsNone(self.mgr.read_run_state('never-ran'))

    def test_corrupt_state_reads_as_none(self) -> None:
        # A half-written file from an older build must not be resumed
        # from — better to start clean than to trust a misread.
        self.mgr.write_run_state('r1', {'version': 1})
        with open(self.mgr.run_state_path('r1'), 'w', encoding='utf-8') as fh:
            fh.write('{not json')
        self.assertIsNone(self.mgr.read_run_state('r1'))

    def test_non_object_state_reads_as_none(self) -> None:
        self.mgr.write_run_state('r1', {'version': 1})
        with open(self.mgr.run_state_path('r1'), 'w', encoding='utf-8') as fh:
            fh.write('[1, 2, 3]')
        self.assertIsNone(self.mgr.read_run_state('r1'))

    def test_unserializable_payload_fails_quietly(self) -> None:
        # Bookkeeping must never take down a run that is succeeding.
        self.assertFalse(self.mgr.write_run_state('r1', {'x': {1, 2}}))

    def test_unwritable_location_fails_quietly(self) -> None:
        blocked = os.path.join(self.tmp, 'worktrees', 'r2')
        os.makedirs(os.path.dirname(blocked), exist_ok=True)
        open(blocked, 'w').close()  # a FILE where the run dir must go
        self.assertFalse(self.mgr.write_run_state('r2', {'version': 1}))


class TestPublishNodeUsesTheBaseItIsGiven(unittest.TestCase):
    """A chunk's PR targets the base it is given, and nothing is probed.

    The base used to be the previous chunk's branch, checked on the
    remote first with a fallback. Every PR now targets `base_branch`,
    which a merge never deletes.
    """

    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix='wt-base-')
        os.makedirs(os.path.join(self.tmp, 'worktrees', 'r1', 'repo'))
        self.calls: list[list[str]] = []

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _mgr(self):
        def rec(cmd, *, cwd=None, env=None):
            self.calls.append(cmd)
            return 'https://github.com/org/repo/pull/9\n'

        return WorktreeManager(
            canonical_root=os.path.join(self.tmp, 'repos'),
            worktree_root=os.path.join(self.tmp, 'worktrees'),
            default_branch='main',
            run=rec,
        )

    def _publish(self, **kw):
        return self._mgr().publish_node(
            'r1', 'refactor', 'https://github.com/org/repo.git',
            title='T', body='B', remote_branch='pipeline/r1-m1', **kw,
        )

    def _pr_base(self) -> str:
        pr = next(c for c in self.calls if c[0] == 'gh')
        return pr[pr.index('--base') + 1]

    def test_the_given_base_is_used(self) -> None:
        self._publish(base_branch='release')
        self.assertEqual(self._pr_base(), 'release')

    def test_no_base_means_the_default_branch(self) -> None:
        self._publish()
        self.assertEqual(self._pr_base(), 'main')

    def test_the_remote_is_never_probed(self) -> None:
        self._publish(base_branch='main')
        self.assertFalse([c for c in self.calls if 'ls-remote' in c])


class TestEditPrBody(unittest.TestCase):
    """The runner edits a chunk's PR once its number is known."""

    def setUp(self) -> None:
        self.calls: list[list[str]] = []

        def rec(cmd, *, cwd=None, env=None):
            self.calls.append(cmd)
            return ''

        self.mgr = WorktreeManager(
            canonical_root='/nonexistent/repos',
            worktree_root='/nonexistent/worktrees',
            default_branch='main',
            run=rec,
        )

    def test_it_edits_that_pr_on_that_repo(self) -> None:
        self.mgr.edit_pr_body(
            'https://github.com/org/repo.git',
            'https://github.com/org/repo/pull/640\n',
            'the body',
        )
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(
            self.calls[0][:5],
            ['gh', 'api', '--method', 'PATCH', 'repos/org/repo/pulls/640'],
        )
        self.assertEqual(self.calls[0][5], '--input')

    def test_a_url_that_is_not_a_pr_of_that_repo_is_refused(self) -> None:
        for url in (
            'Pushed pipeline/r1-m1 (m1-build)',
            'https://github.com/other/repo/pull/640',
            'https://github.com/org/repo/pull/640/files',
            'https://github.com/org/repo/pull/abc',
        ):
            with self.subTest(url=url):
                with self.assertRaises(click.ClickException):
                    self.mgr.edit_pr_body(
                        'https://github.com/org/repo.git', url, 'b'
                    )
        self.assertEqual(self.calls, [])


class TestPrNumber(unittest.TestCase):
    def test_a_pr_url_of_the_repo_yields_its_number(self) -> None:
        self.assertEqual(
            pr_number('https://github.com/org/repo/pull/12', 'org/repo'),
            12,
        )

    def test_anything_else_yields_none(self) -> None:
        for url in ('', 'https://github.com/org/repo/issues/12',
                    'https://github.com/org/other/pull/12'):
            with self.subTest(url=url):
                self.assertIsNone(pr_number(url, 'org/repo'))


class TestRunArtifact(unittest.TestCase):
    """Durable records that must outlive what produced them — a
    reviewer's report survives the disposal of its own microVM."""

    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix='wt-art-')
        self.mgr = WorktreeManager(
            canonical_root=os.path.join(self.tmp, 'repos'),
            worktree_root=os.path.join(self.tmp, 'worktrees'),
            default_branch='main',
            run=lambda cmd, **kw: '',
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _read(self, run_id, relpath):
        with open(
            os.path.join(self.mgr.run_dir(run_id), relpath), encoding='utf-8'
        ) as fh:
            return fh.read()

    def test_nested_path_is_created(self) -> None:
        self.assertTrue(
            self.mgr.write_run_artifact('r1', 'reviews/m1-sec-r1.md', '# hi')
        )
        self.assertEqual(self._read('r1', 'reviews/m1-sec-r1.md'), '# hi')

    def test_it_lives_in_the_run_dir_not_the_repo(self) -> None:
        # Orchestrator record, not a tracked file: no node commits it.
        self.mgr.write_run_artifact('r1', 'reviews/a.md', 'x')
        self.assertFalse(
            os.path.exists(
                os.path.join(self.mgr.run_dir('r1'), 'repo', 'reviews')
            )
        )

    def test_rewrite_leaves_no_temp_file(self) -> None:
        self.mgr.write_run_artifact('r1', 'reviews/a.md', 'one')
        self.mgr.write_run_artifact('r1', 'reviews/a.md', 'two')
        self.assertEqual(self._read('r1', 'reviews/a.md'), 'two')
        left = os.listdir(os.path.join(self.mgr.run_dir('r1'), 'reviews'))
        self.assertEqual(left, ['a.md'])

    def test_an_escaping_path_is_refused(self) -> None:
        # The relpath is composed from pipeline ids; a hostile one must
        # not be able to write outside the run dir.
        for bad in ('../escaped.md', '/etc/x.md', 'a/../../out.md', ''):
            with self.subTest(bad=bad):
                self.assertFalse(self.mgr.write_run_artifact('r1', bad, 'x'))

    def test_it_reads_back(self) -> None:
        self.mgr.write_run_artifact('r1', 'security/s/r1-1/a.sarif', '{}')
        self.assertEqual(
            self.mgr.read_run_artifact('r1', 'security/s/r1-1/a.sarif'), '{}'
        )

    def test_a_missing_one_reads_as_none(self) -> None:
        self.assertIsNone(self.mgr.read_run_artifact('r1', 'nope.md'))

    def test_reading_an_escaping_path_is_refused(self) -> None:
        # Beside the run dir, where '../' from inside it lands.
        os.makedirs(self.mgr.run_dir('r1'), exist_ok=True)
        outside = os.path.join(
            os.path.dirname(self.mgr.run_dir('r1')), 'outside.md'
        )
        with open(outside, 'w', encoding='utf-8') as fh:
            fh.write('host file')
        for bad in ('../outside.md', outside, 'a/../../outside.md', ''):
            with self.subTest(bad=bad):
                self.assertIsNone(self.mgr.read_run_artifact('r1', bad))

    def test_an_unwritable_location_fails_quietly(self) -> None:
        # Recording something must never fail a run that is succeeding.
        blocked = os.path.join(self.tmp, 'worktrees', 'r3')
        os.makedirs(os.path.dirname(blocked), exist_ok=True)
        open(blocked, 'w').close()  # a FILE where the run dir must go
        self.assertFalse(self.mgr.write_run_artifact('r3', 'a.md', 'x'))


if __name__ == '__main__':
    unittest.main()
