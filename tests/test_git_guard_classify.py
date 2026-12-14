"""Which git invocations the git-write hook counts as read-only.

The hook allows a git command only when it knows the command reads, so
each case here pins one form on the right side: reads stay allowed,
and every write, unknown subcommand or option that does more is
refused. Run from the repository root.
"""

from __future__ import annotations

import shlex
import unittest

from sbx_omnigent.git_guard.classify import git_is_read_only
from sbx_omnigent.git_guard.flags import (
    long_flag_names,
    positionals,
    short_flag_letters,
)


def _reads(command: str) -> bool:
    return git_is_read_only(shlex.split(command))


class TestFlags(unittest.TestCase):
    def test_positionals_skip_flags_and_their_values(self) -> None:
        found = positionals(
            ['-v', '--sort', 'name', 'a', '--x=y', 'b'], {'--sort'}
        )
        self.assertEqual(found, ['a', 'b'])

    def test_everything_after_double_dash_is_positional(self) -> None:
        self.assertEqual(positionals(['--', '-d', 'x'], set()), ['-d', 'x'])

    def test_a_lone_dash_is_positional(self) -> None:
        self.assertEqual(positionals(['-'], set()), ['-'])

    def test_a_value_flag_swallows_a_following_double_dash(self) -> None:
        self.assertEqual(positionals(['-o', '--', 'x'], {'-o'}), ['x'])

    def test_bundled_short_flags_are_split(self) -> None:
        self.assertEqual(short_flag_letters(['-vD', '--delete']), {'v', 'D'})

    def test_a_lone_dash_has_no_letters(self) -> None:
        self.assertEqual(short_flag_letters(['-']), set())

    def test_long_flags_lose_their_values(self) -> None:
        self.assertEqual(long_flag_names(['--a=1', '-b', 'c']), {'--a'})


class TestReadOnly(unittest.TestCase):
    def assert_reads(self, *commands: str) -> None:
        for command in commands:
            with self.subTest(command=command):
                self.assertTrue(_reads(command))

    def assert_writes(self, *commands: str) -> None:
        for command in commands:
            with self.subTest(command=command):
                self.assertFalse(_reads(command))

    def test_no_subcommand_runs_nothing(self) -> None:
        self.assert_reads('', '--version', '-C /x', '-c a=b', '--help')

    def test_read_only_subcommands(self) -> None:
        self.assert_reads(
            'status', 'log --oneline -1', 'diff HEAD', 'show x',
            'blame f', 'rev-parse HEAD', 'ls-files', 'ls-remote o',
            'merge-base a b', 'for-each-ref', 'describe', 'grep x',
        )

    def test_global_options_are_skipped(self) -> None:
        self.assert_reads(
            '-C /x status', '-c a=b log', '--git-dir /x/.git status',
            '--no-pager log', '--work-tree /x diff',
        )

    def test_a_global_option_value_is_not_the_subcommand(self) -> None:
        self.assert_writes('-C status commit', '-c log push')

    def test_writes_and_unknown_subcommands(self) -> None:
        self.assert_writes(
            'commit -m x', 'push', 'reset --hard', 'checkout x',
            'switch x', 'merge x', 'rebase x', 'add .', 'rm f', 'mv a b',
            'cherry-pick x', 'revert x', 'restore f', 'clean -fd',
            'gc', 'init', 'clone u', 'am x', 'apply p', 'frob',
            '-C /x commit',
        )

    def test_branch_listings(self) -> None:
        self.assert_reads(
            'branch', 'branch -a', 'branch -v', 'branch --show-current',
            'branch --list "x*"', 'branch -l x', 'branch --contains HEAD',
            'branch --sort name', 'branch --format %(refname)',
        )

    def test_branch_writes(self) -> None:
        self.assert_writes(
            'branch x', 'branch -d x', 'branch -vD x', 'branch -m a b',
            'branch -M b', 'branch -c a b', 'branch -f x y',
            'branch -u o/x', 'branch -t x y', 'branch --delete x',
            'branch --set-upstream-to=o/x', 'branch --unset-upstream',
            'branch --edit-description', 'branch --no-track x y',
            'branch --create-reflog x', 'branch --list -d x',
            'branch -uo/x',
        )

    def test_tag_listings(self) -> None:
        self.assert_reads(
            'tag', 'tag -l', 'tag --list "v*"', 'tag --points-at HEAD',
        )

    def test_tag_writes(self) -> None:
        self.assert_writes(
            'tag v1', 'tag -a v1', 'tag -s v1', 'tag -d v1', 'tag -f v1',
            'tag -m x v1', 'tag -F f v1', 'tag -e v1', 'tag -u k v1',
            'tag --annotate v1', 'tag --message=x v1', 'tag --sign v1',
        )

    def test_stash(self) -> None:
        self.assert_reads('stash list', 'stash show')
        self.assert_writes('stash', 'stash push', 'stash pop', 'stash drop')

    def test_remote(self) -> None:
        self.assert_reads(
            'remote', 'remote -v', 'remote --verbose', 'remote show o',
            'remote get-url o', 'remote -v show o',
        )
        self.assert_writes(
            'remote add o u', 'remote set-url o u', 'remote remove o',
            'remote prune o', 'remote rename a b',
        )

    def test_config_reads(self) -> None:
        self.assert_reads(
            'config user.name', 'config --get a.b', 'config --get-all a',
            'config --list', 'config -l', 'config get a.b', 'config list',
            'config --file f a.b', 'config -f f --get a.b',
            'config --get-regexp x', 'config --type bool a.b',
        )

    def test_config_writes(self) -> None:
        self.assert_writes(
            'config user.name x', 'config set a b', 'config unset a',
            'config edit', 'config -e', 'config --edit', 'config --add a b',
            'config --unset a', 'config --unset-all a',
            'config --replace-all a b', 'config --rename-section a b',
            'config --remove-section a', 'config rename-section a b',
            'config remove-section a', 'config --file f a b',
            'config --get a --unset b', 'config', 'config -e a.b',
        )

    def test_reflog(self) -> None:
        self.assert_reads('reflog', 'reflog show', 'reflog -n 5')
        self.assert_writes(
            'reflog expire --all', 'reflog delete x', 'reflog drop',
            'reflog write x',
        )

    def test_worktree_submodule_and_notes(self) -> None:
        self.assert_reads(
            'worktree list', 'submodule', 'submodule status',
            'submodule summary', 'notes', 'notes list', 'notes show',
        )
        self.assert_writes(
            'worktree', 'worktree add x', 'worktree remove x',
            'submodule update', 'submodule init', 'notes add',
            'notes remove',
        )


class TestFetchAndPull(unittest.TestCase):
    def test_plain_fetches_read(self) -> None:
        for command in (
            'fetch', 'fetch origin', 'fetch --all --prune', 'fetch o main',
            'fetch https://host/x.git', 'fetch --depth 1 o',
            'fetch -j 4 o', 'fetch --filter blob:none o',
            'fetch --depth 1 https://host/x.git',
        ):
            with self.subTest(command=command):
                self.assertTrue(_reads(command))

    def test_fetches_that_write_more(self) -> None:
        for command in (
            'fetch o main:main', 'fetch o +x:y', 'fetch --prune-tags',
            'fetch -P', 'fetch -u o', 'fetch --update-head-ok o',
            'fetch --set-upstream o', 'fetch --refmap x o',
            'fetch --upload-pack=cmd o', 'fetch /path/to/repo a:b',
        ):
            with self.subTest(command=command):
                self.assertFalse(_reads(command))

    def test_fast_forward_pulls_read(self) -> None:
        for command in (
            'pull --ff-only', 'pull --ff-only origin main',
            'pull --ff-only -s ort o main',
        ):
            with self.subTest(command=command):
                self.assertTrue(_reads(command))

    def test_other_pulls_write(self) -> None:
        for command in (
            'pull', 'pull origin main', 'pull --rebase',
            'pull --ff-only --rebase', 'pull --ff-only -r',
            'pull --ff-only --no-ff', 'pull --ff-only --ff',
            'pull --ff-only --squash', 'pull --ff-only --autostash',
            'pull --ff-only --commit', 'pull --ff-only o a:b',
            'pull --ff-only --rebase=merges', 'pull --ff-only -P',
        ):
            with self.subTest(command=command):
                self.assertFalse(_reads(command))


if __name__ == '__main__':
    unittest.main()
