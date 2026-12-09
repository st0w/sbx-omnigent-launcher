"""Which users the sbx service answers, read from a root-owned file."""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from collections.abc import Callable

from sbx_omnigent.sbx_access import config
from sbx_omnigent.sbx_access.config import Caller, ConfigError, Settings

#: The users the tests' fake lookup knows.
_USERS = {'run-alpha': 5001, 'run-beta': 5002}

_ONE = '''\
worktree_root: /srv/worktrees
runners:
  - user: run-alpha
    project: alpha
    run_root: /srv/runs/alpha
'''


class _ConfigFile(unittest.TestCase):
    """A config file in a folder this user owns, trusted as root's."""

    def setUp(self) -> None:
        self.dir = tempfile.mkdtemp(prefix='sbx-service-config-')
        self.addCleanup(shutil.rmtree, self.dir, True)
        os.chmod(self.dir, 0o755)
        self.path = os.path.join(self.dir, 'sbx-service.yaml')

    def write(self, text: str, mode: int = 0o644) -> None:
        with open(self.path, 'w', encoding='utf-8') as handle:
            handle.write(text)
        os.chmod(self.path, mode)

    def load(
        self,
        *,
        trusted_uid: int | None = None,
        uid_of: Callable[[str], int | None] = _USERS.get,
    ) -> dict[int, Caller]:
        return self.settings(trusted_uid=trusted_uid, uid_of=uid_of).callers

    def settings(
        self,
        *,
        trusted_uid: int | None = None,
        uid_of: Callable[[str], int | None] = _USERS.get,
    ) -> Settings:
        return config.load(
            self.path,
            trusted_uid=os.geteuid() if trusted_uid is None else trusted_uid,
            uid_of=uid_of,
        )

    def refused(self, text: str) -> str:
        self.write(text)
        with self.assertRaises(ConfigError) as caught:
            self.load()
        return str(caught.exception)


class TestReadingTheCallers(_ConfigFile):
    def test_each_caller_is_keyed_by_its_uid(self) -> None:
        self.write(_ONE)
        self.assertEqual(self.load(), {
            5001: Caller('run-alpha', 5001, 'alpha', '/srv/runs/alpha'),
        })

    def test_two_callers(self) -> None:
        self.write(_ONE + '''\
  - user: run-beta
    project: beta
    run_root: /srv/runs/beta
''')
        self.assertEqual(sorted(self.load()), [5001, 5002])

    def test_no_runners_answers_nobody(self) -> None:
        self.write('worktree_root: /srv/worktrees\nrunners: []\n')
        self.assertEqual(self.load(), {})

    def test_the_servers_worktree_root_is_read(self) -> None:
        self.write(_ONE)
        self.assertEqual(self.settings().worktree_root, '/srv/worktrees')


class TestTrust(_ConfigFile):
    """Only root may decide who has VMs made for them."""

    def test_a_file_another_user_owns_is_refused(self) -> None:
        self.write(_ONE)
        with self.assertRaises(ConfigError) as caught:
            self.load(trusted_uid=os.geteuid() + 1)
        self.assertIn('owned by root', str(caught.exception))

    def test_a_group_writable_file_is_refused(self) -> None:
        self.write(_ONE, mode=0o664)
        with self.assertRaises(ConfigError):
            self.load()

    def test_an_other_writable_file_is_refused(self) -> None:
        self.write(_ONE, mode=0o646)
        with self.assertRaises(ConfigError):
            self.load()

    def test_a_writable_folder_is_refused(self) -> None:
        self.write(_ONE)
        os.chmod(self.dir, 0o775)
        with self.assertRaises(ConfigError) as caught:
            self.load()
        self.assertIn('folder', str(caught.exception))

    def test_a_link_is_refused(self) -> None:
        target = os.path.join(self.dir, 'real.yaml')
        with open(target, 'w', encoding='utf-8') as handle:
            handle.write(_ONE)
        os.symlink(target, self.path)
        with self.assertRaises(ConfigError):
            self.load()

    def test_a_folder_in_place_of_the_file_is_refused(self) -> None:
        os.mkdir(self.path)
        with self.assertRaises(ConfigError):
            self.load()

    def test_a_missing_file_is_refused(self) -> None:
        with self.assertRaises(ConfigError) as caught:
            self.load()
        self.assertIn(self.path, str(caught.exception))


class TestMalformed(_ConfigFile):
    """Each refusal names the setting, in the launcher's words."""

    def test_not_yaml(self) -> None:
        self.assertIn('not YAML', self.refused('runners: [\n'))

    def test_not_a_mapping(self) -> None:
        self.assertIn('mapping', self.refused('- a\n'))

    def test_no_runners(self) -> None:
        self.assertIn('runners is missing', self.refused('{}\n'))

    def test_no_worktree_root(self) -> None:
        text = _ONE.replace('worktree_root: /srv/worktrees\n', '')
        self.assertIn('worktree_root is missing', self.refused(text))

    def test_a_relative_worktree_root(self) -> None:
        text = _ONE.replace('/srv/worktrees', 'worktrees')
        self.assertIn('worktree_root must be an absolute', self.refused(text))

    def test_an_unknown_setting(self) -> None:
        self.assertIn(
            'extra is not a setting', self.refused(_ONE + 'extra: 1\n')
        )

    def test_a_missing_run_root(self) -> None:
        text = (
            'worktree_root: /srv/worktrees\n'
            'runners:\n  - user: run-alpha\n    project: alpha\n'
        )
        self.assertIn('runners[0].run_root is missing', self.refused(text))

    def test_a_relative_run_root(self) -> None:
        self.assertIn(
            'absolute', self.refused(_ONE.replace('/srv/runs/alpha', 'runs'))
        )

    def test_the_root_folder_as_run_root(self) -> None:
        self.assertIn(
            'absolute', self.refused(_ONE.replace('/srv/runs/alpha', '/'))
        )

    def test_a_run_root_with_dot_dot(self) -> None:
        text = _ONE.replace('/srv/runs/alpha', '/srv/runs/../etc')
        self.assertIn('plainly', self.refused(text))

    def test_a_bad_project_name(self) -> None:
        text = _ONE.replace('project: alpha', 'project: ../alpha')
        self.assertIn('project is not a valid name', self.refused(text))

    def test_a_project_name_too_long_for_a_sandbox_name(self) -> None:
        text = _ONE.replace('project: alpha', f'project: {"a" * 33}')
        self.assertIn('project is not a valid name', self.refused(text))

    def test_a_project_name_ending_in_a_dash(self) -> None:
        text = _ONE.replace('project: alpha', 'project: alpha-')
        self.assertIn('project is not a valid name', self.refused(text))

    def test_a_number_for_a_user(self) -> None:
        text = _ONE.replace('user: run-alpha', 'user: 5001')
        self.assertIn('user must be a string', self.refused(text))

    def test_pydantics_words_never_reach_the_operator(self) -> None:
        text = _ONE.replace('user: run-alpha', 'user: 5001')
        self.assertNotIn('pydantic', self.refused(text))


class TestCallersMustBeDistinct(_ConfigFile):
    def _two(self, **beta: str) -> str:
        entry = {'user': 'run-beta', 'project': 'beta',
                 'run_root': '/srv/runs/beta', **beta}
        return _ONE + ''.join(
            ('  - ' if i == 0 else '    ') + f'{k}: {v}\n'
            for i, (k, v) in enumerate(entry.items())
        )

    def test_an_unknown_user_is_refused(self) -> None:
        self.assertIn(
            "no user 'run-gamma'", self.refused(self._two(user='run-gamma'))
        )

    def test_root_is_refused(self) -> None:
        self.write(_ONE)
        with self.assertRaises(ConfigError):
            self.load(uid_of=lambda _user: 0)

    def test_the_services_own_user_is_refused(self) -> None:
        self.write(_ONE)
        with self.assertRaises(ConfigError) as caught:
            self.load(uid_of=lambda _user: os.geteuid())
        self.assertIn('runs sbx itself', str(caught.exception))

    def test_one_user_twice_is_refused(self) -> None:
        self.assertIn(
            'named twice', self.refused(self._two(user='run-alpha'))
        )

    def test_one_project_twice_is_refused(self) -> None:
        self.assertIn(
            "project 'alpha' is named twice",
            self.refused(self._two(project='alpha')),
        )

    def test_one_run_root_twice_is_refused(self) -> None:
        self.assertIn(
            'overlap', self.refused(self._two(run_root='/srv/runs/alpha'))
        )

    def test_a_run_root_inside_another_is_refused(self) -> None:
        text = self._two(run_root='/srv/runs/alpha/beta')
        self.assertIn('overlap', self.refused(text))

    def test_a_run_root_around_another_is_refused(self) -> None:
        self.assertIn('overlap', self.refused(self._two(run_root='/srv/runs')))

    def test_a_project_named_like_the_start_of_another_is_refused(
        self,
    ) -> None:
        # alpha could otherwise name a VM that reads as alpha-beta's.
        self.assertIn(
            'confused', self.refused(self._two(project='alpha-beta'))
        )

    def test_a_run_root_holding_the_worktree_root_is_refused(self) -> None:
        # Its runner could then write the server's published files.
        text = _ONE.replace('/srv/runs/alpha', '/srv')
        self.assertIn('holds the worktree root', self.refused(text))

    def test_a_run_root_that_is_the_worktree_root_is_refused(self) -> None:
        text = _ONE.replace('/srv/runs/alpha', '/srv/worktrees')
        self.assertIn('holds the worktree root', self.refused(text))

    def test_a_run_root_inside_the_worktree_root_is_kept(self) -> None:
        self.write(_ONE.replace('/srv/runs/alpha', '/srv/worktrees/alpha'))
        self.assertEqual(len(self.load()), 1)

    def test_a_run_root_sharing_only_a_prefix_is_kept(self) -> None:
        self.write(self._two(run_root='/srv/runs/alphabet'))
        self.assertEqual(len(self.load()), 2)


if __name__ == '__main__':
    unittest.main()
