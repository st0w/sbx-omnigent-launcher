"""A repository on GitHub is mirrored with the publish token.

Run: python -m unittest tests.test_mirrors
"""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest

import click

from sbx_omnigent.mirrors import display_url, on_github
from sbx_omnigent.worktrees import WorktreeManager

_REPO = 'https://github.com/o/r'


class _Git:
    """Records each command and the token in its environment."""

    def __init__(self) -> None:
        self.calls: list[tuple[list[str], str | None]] = []
        self.origin = _REPO

    def __call__(
        self,
        cmd: list[str],
        *,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
    ) -> str:
        self.calls.append((cmd, (env or {}).get('GH_TOKEN')))
        if 'config' in cmd:
            return f'{self.origin}\n'
        return ''


class _MirrorCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix='mirrors-')
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.git = _Git()

    def manager(self, token: str | None = 'tok') -> WorktreeManager:
        return WorktreeManager(
            canonical_root=os.path.join(self.tmp, 'repos'),
            worktree_root=os.path.join(self.tmp, 'worktrees'),
            run=self.git,
            publish_token=token,
        )

    def fetched(self, repo: str, token: str | None = 'tok') -> None:
        """Mirror *repo* once, then fetch it again."""
        manager = self.manager(token)
        os.makedirs(manager.ensure_canonical(repo))
        manager.ensure_canonical(repo)

    def network(self) -> list[tuple[list[str], str | None]]:
        """:returns: The clone and the fetch, as run."""
        return [
            (cmd, token) for cmd, token in self.git.calls
            if 'clone' in cmd or 'fetch' in cmd
        ]


class TestAGitHubRepository(_MirrorCase):
    def test_clone_and_fetch_carry_the_token(self) -> None:
        self.fetched(_REPO)
        self.assertEqual([t for _c, t in self.network()], ['tok', 'tok'])

    def test_the_hosts_credential_helper_is_cleared(self) -> None:
        self.fetched(_REPO)
        for cmd, _t in self.network():
            with self.subTest(cmd=cmd):
                self.assertEqual(cmd[1:3], ['-c', 'credential.helper='])

    def test_reading_the_mirrors_origin_carries_no_token(self) -> None:
        self.fetched(_REPO)
        self.assertEqual(
            [t for c, t in self.git.calls if 'config' in c], [None]
        )

    def test_without_a_token_the_host_fetches_as_before(self) -> None:
        self.fetched(_REPO, token=None)
        self.assertEqual(
            [c[:2] for c, _t in self.network()],
            [['git', 'clone'], ['git', '-C']],
        )


class TestAnotherRepository(_MirrorCase):
    def test_a_local_checkout_never_gets_the_token(self) -> None:
        self.git.origin = '/srv/app'
        self.fetched('/srv/app')
        self.assertEqual([t for _c, t in self.network()], [None, None])

    def test_an_ssh_remote_never_gets_the_token(self) -> None:
        self.git.origin = 'git@github.com:o/r.git'
        self.fetched('git@github.com:o/r.git')
        self.assertEqual([t for _c, t in self.network()], [None, None])


class TestAMirrorOfAnotherRepository(_MirrorCase):
    def test_is_refused_before_any_fetch(self) -> None:
        manager = self.manager()
        os.makedirs(manager.canonical_path(_REPO))
        self.git.origin = 'https://github.com/o/other'
        with self.assertRaisesRegex(click.ClickException, 'not'):
            manager.ensure_canonical(_REPO)
        self.assertEqual(self.network(), [])


class TestWhatCountsAsGitHub(unittest.TestCase):
    def test_only_https_on_github(self) -> None:
        for url, expected in (
            (_REPO, True),
            ('https://github.com/o/r.git', True),
            ('http://github.com/o/r', False),
            ('https://github.com.evil.example/o/r', False),
            ('https://evil.example/https://github.com/o/r', False),
            ('git@github.com:o/r.git', False),
            ('/srv/app', False),
        ):
            with self.subTest(url=url):
                self.assertEqual(on_github(url), expected)

    def test_a_printed_url_hides_its_userinfo(self) -> None:
        self.assertEqual(
            display_url('https://tok@github.com/o/r'),
            'https://***@github.com/o/r',
        )


if __name__ == '__main__':
    unittest.main()
