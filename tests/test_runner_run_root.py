"""A project's run root: its runs, mirrors and records, its own.

Run: python -m unittest tests.test_runner_run_root
"""

from __future__ import annotations

import contextlib
import os
import pwd
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import click
from click.testing import CliRunner, Result

from sbx_omnigent.runner import cli
from sbx_omnigent.runner.run_folder import RUNS_DIR
from sbx_omnigent.runner.run_root import (
    CANONICAL_DIR,
    RunHome,
    checked_run_root,
    run_home,
)

_ME = os.geteuid()

#: A user no test folder belongs to.
_OTHER = _ME + 4242

_SERVER = 'http://127.0.0.1:6767'


class _Folders(unittest.TestCase):
    """A scratch folder with a worktree root and a run root in it."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.top = Path(tmp.name).resolve()
        self.top.chmod(0o755)
        self.worktrees = self.top / 'worktrees'
        self.worktrees.mkdir()
        self.worktrees.chmod(0o755)
        self.root = self.top / 'runs-example'
        self.root.mkdir()
        self.root.chmod(0o750)

    def home(
        self, run_root: Path | None, canonical: Path | None = None
    ) -> RunHome:
        return run_home(
            run_root=None if run_root is None else str(run_root),
            canonical_root=None if canonical is None else str(canonical),
            worktree_root=str(self.worktrees),
        )

    def checked(self, run_root: Path | str, *, uid: int = _ME) -> str:
        return checked_run_root(str(run_root), str(self.worktrees), uid=uid)

    def refusal(self, run_root: Path | str, *, uid: int = _ME) -> str:
        with self.assertRaises(click.ClickException) as caught:
            self.checked(run_root, uid=uid)
        return caught.exception.message


class TestRunHome(_Folders):
    def test_without_a_run_root_nothing_moves(self) -> None:
        mirrors = self.top / 'canonical'
        self.assertEqual(
            self.home(None, mirrors),
            RunHome(str(self.worktrees), str(mirrors)),
        )

    def test_without_either_root_the_mirrors_have_no_home(self) -> None:
        with self.assertRaises(click.UsageError) as caught:
            self.home(None)
        self.assertIn('--canonical-root', caught.exception.message)

    def test_a_run_root_holds_the_runs_and_the_mirrors(self) -> None:
        self.assertEqual(
            self.home(self.root),
            RunHome(str(self.root), str(self.root / CANONICAL_DIR)),
        )

    def test_a_run_root_given_through_a_link_is_resolved(self) -> None:
        # The server matches a VM claim by the resolved worktree path.
        link = self.top / 'link'
        link.symlink_to(self.root)
        self.assertEqual(self.home(link).base, str(self.root))

    def test_mirrors_named_inside_the_run_root_are_kept(self) -> None:
        mirrors = self.root / 'mirrors'
        self.assertEqual(
            self.home(self.root, mirrors).canonical_root, str(mirrors)
        )

    def test_mirrors_named_through_a_link_are_resolved(self) -> None:
        mirrors = self.root / 'mirrors'
        mirrors.mkdir()
        link = self.top / 'mirrors-link'
        link.symlink_to(mirrors)
        self.assertEqual(
            self.home(self.root, link).canonical_root, str(mirrors)
        )

    def test_mirrors_outside_the_run_root_are_refused(self) -> None:
        with self.assertRaises(click.UsageError) as caught:
            self.home(self.root, self.top / 'canonical')
        self.assertIn('outside --run-root', caught.exception.message)

    def test_mirrors_linked_out_of_the_run_root_are_refused(self) -> None:
        outside = self.top / 'canonical'
        outside.mkdir()
        (self.root / 'mirrors').symlink_to(outside)
        with self.assertRaises(click.UsageError):
            self.home(self.root, self.root / 'mirrors')

    def test_a_run_root_of_another_user_is_refused_by_default(self) -> None:
        with (
            mock.patch('os.geteuid', return_value=_OTHER),
            self.assertRaises(click.ClickException) as caught,
        ):
            self.home(self.root)
        self.assertIn("not to this runner's user", caught.exception.message)


class TestCheckedRunRoot(_Folders):
    def test_a_private_root_is_accepted(self) -> None:
        self.assertEqual(self.checked(self.root), str(self.root))

    def test_a_root_the_group_may_write_is_accepted(self) -> None:
        # The server's user writes the worktrees a session mounts.
        self.root.chmod(0o770)
        self.assertEqual(self.checked(self.root), str(self.root))

    def test_a_root_under_the_worktree_root_is_accepted(self) -> None:
        inside = self.worktrees / 'example'
        inside.mkdir()
        self.assertEqual(self.checked(inside), str(inside))

    def test_a_relative_root_is_refused(self) -> None:
        self.assertIn('not an absolute path', self.refusal('runs'))

    def test_a_missing_root_is_refused(self) -> None:
        self.assertIn('cannot read', self.refusal(self.top / 'gone'))

    def test_a_file_is_refused(self) -> None:
        file = self.top / 'file'
        file.write_text('')
        self.assertIn('not a folder', self.refusal(file))

    def test_a_root_holding_the_worktree_root_is_refused(self) -> None:
        self.assertIn('holds the worktree root', self.refusal(self.top))

    def test_the_worktree_root_itself_is_refused(self) -> None:
        self.assertIn(
            'holds the worktree root', self.refusal(self.worktrees)
        )

    def test_a_root_of_another_user_is_refused(self) -> None:
        message = self.refusal(self.root, uid=_OTHER)
        owner = pwd.getpwuid(_ME).pw_name
        self.assertIn(f'belongs to {owner}, not', message)
        self.assertIn(f'uid {_OTHER}', message)

    def test_a_root_any_user_may_write_is_refused(self) -> None:
        self.root.chmod(0o757)
        self.assertIn('written by any user', self.refusal(self.root))

    def test_a_parent_the_group_may_write_is_refused(self) -> None:
        self.top.chmod(0o775)
        self.assertIn('not sticky', self.refusal(self.root))

    def test_a_parent_any_user_may_write_is_refused(self) -> None:
        self.top.chmod(0o757)
        self.assertIn('not sticky', self.refusal(self.root))

    def test_a_sticky_parent_anyone_may_write_is_accepted(self) -> None:
        self.top.chmod(0o1777)
        self.assertEqual(self.checked(self.root), str(self.root))


class TestParentOwners(_Folders):
    """Who may own a folder above the run root."""

    def owned(self, owners: dict[Path, int]) -> str:
        real = os.lstat

        def lstat(path: str) -> os.stat_result:
            got = real(path)
            uid = owners.get(Path(path), got.st_uid)
            fields = list(got[:10])
            fields[4] = uid
            return os.stat_result(fields)

        return checked_run_root(
            str(self.root), str(self.worktrees), uid=_ME, lstat=lstat
        )

    def test_a_parent_of_another_user_is_refused(self) -> None:
        with self.assertRaises(click.ClickException) as caught:
            self.owned({self.top: _OTHER})
        self.assertIn('could replace the run root', caught.exception.message)

    def test_a_parent_of_root_is_accepted(self) -> None:
        self.assertEqual(self.owned({self.top: 0}), str(self.root))

    def test_a_parent_of_the_servers_user_is_accepted(self) -> None:
        # The owner of the worktree root.
        self.assertEqual(
            self.owned({self.top: _OTHER, self.worktrees: _OTHER}),
            str(self.root),
        )

    def test_every_parent_up_to_the_top_is_read(self) -> None:
        with self.assertRaises(click.ClickException) as caught:
            self.owned({Path('/'): _OTHER})
        self.assertIn('/, above --run-root', caught.exception.message)


class TestCommand(_Folders):
    """The runner keeps its work where --run-root says."""

    def invoke(self, *args: str) -> Result:
        loaded = mock.Mock(name='config')
        loaded.name = 'app'
        loaded.base_branch = 'main'
        replaced: dict[str, mock.Mock] = {
            'load_pipeline': mock.Mock(return_value=loaded),
            'preflight_sbx': mock.Mock(),
            'resolve_publish_token': mock.Mock(),
            'read_operator_egress': mock.Mock(return_value=None),
            'preflight_egress': mock.Mock(),
            'preflight_disk': mock.Mock(),
            'preflight_codex_auth': mock.Mock(),
            'preflight_codex_login': mock.Mock(),
            'ensure_pipeline_image': mock.Mock(),
            'install_agents': mock.Mock(return_value={}),
            '_drive': mock.Mock(),
            'agy': mock.Mock(),
        }
        config = self.top / 'pipeline.yaml'
        config.write_text('name: app\n')
        with contextlib.ExitStack() as stack:
            self.patched = {
                name: stack.enter_context(mock.patch.object(cli, name, new))
                for name, new in replaced.items()
            }
            return CliRunner().invoke(cli.main, [
                '-c', str(config), '--server', _SERVER,
                '--worktree-root', str(self.worktrees),
                '--run-id', 'm6', '--skip-disk-check', '--skip-agy-check',
                *args,
            ], env={'OMNI_SBX_CANONICAL_ROOT': None})

    def driven(self) -> tuple[str, str]:
        kwargs = self.patched['_drive'].call_args.kwargs
        return kwargs['worktree_root'], kwargs['canonical_root']

    def test_runs_and_mirrors_go_under_the_run_root(self) -> None:
        result = self.invoke('--run-root', str(self.root))
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(
            self.driven(),
            (
                str(self.root / RUNS_DIR / 'app'),
                str(self.root / CANONICAL_DIR),
            ),
        )

    def test_without_a_run_root_nothing_moves(self) -> None:
        mirrors = self.top / 'canonical'
        result = self.invoke('--canonical-root', str(mirrors))
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(
            self.driven(),
            (str(self.worktrees / RUNS_DIR / 'app'), str(mirrors)),
        )

    def test_without_either_root_the_run_is_refused(self) -> None:
        result = self.invoke()
        self.assertEqual(result.exit_code, 2, result.output)
        self.assertIn('--canonical-root', result.output)

    def test_an_open_run_root_is_refused_before_any_check(self) -> None:
        self.root.chmod(0o757)
        result = self.invoke('--run-root', str(self.root))
        self.assertEqual(result.exit_code, 1, result.output)
        self.assertIn('written by any user', result.output)
        self.patched['preflight_sbx'].assert_not_called()
