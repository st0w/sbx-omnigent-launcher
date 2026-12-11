"""A session's VM mounts only what its owner's project may."""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from collections.abc import Mapping

import click
from omnigent.server.managed_hosts import (
    ManagedSandboxConfig,
    ManagedSandboxDeployment,
    build_owner_launcher,
)

from sbx_omnigent.entrypoint import _SbxParseSandboxConfig
from sbx_omnigent.launcher import SbxLauncher
from sbx_omnigent.session_mounts import (
    OWNER_PROVIDER,
    SessionMounts,
    owner_payload,
    parse_run_roots,
    with_owner,
)

_SERVER_URL = 'http://host.docker.internal:6767'


class TestReadingTheRunRoots(unittest.TestCase):
    wt = '/srv/worktrees'

    def refused(self, raw: object, words: str, wt: str | None = wt) -> None:
        with self.assertRaises(ValueError) as caught:
            parse_run_roots(raw, wt)
        self.assertIn(words, str(caught.exception))

    def test_absent_is_none(self) -> None:
        self.assertEqual(parse_run_roots(None, self.wt), {})
        self.assertEqual(parse_run_roots(None, None), {})

    def test_each_account_and_its_root(self) -> None:
        raw = {
            'pipeline-alpha': '/srv/worktrees/runs/alpha',
            'pipeline-beta@example.com': '/srv/runs/beta',
        }
        self.assertEqual(parse_run_roots(raw, self.wt), raw)

    def test_not_a_mapping_or_empty(self) -> None:
        for raw in (['pipeline-alpha'], '/srv/runs', {}):
            with self.subTest(raw=raw):
                self.refused(raw, 'must map account names to folders')

    def test_without_a_worktree_root(self) -> None:
        self.refused(
            {'pipeline-alpha': '/srv/runs/alpha'}, 'needs', wt=None
        )

    def test_a_name_that_is_no_account(self) -> None:
        for account in ('Pipeline', '-x', 'a b', 1, ''):
            with self.subTest(account=account):
                self.refused({account: '/srv/runs/a'}, 'not an account name')

    def test_a_root_that_is_not_a_plain_absolute_folder(self) -> None:
        for root in ('runs/a', '/', '/srv/runs/a/', '/srv/../a',
                     '/srv//a', None, 3):
            with self.subTest(root=root):
                self.refused({'pipeline-alpha': root}, 'must be an absolute')

    def test_roots_that_overlap(self) -> None:
        self.refused(
            {'pipeline-alpha': '/srv/runs', 'pipeline-beta': '/srv/runs/b'},
            "'pipeline-alpha' and 'pipeline-beta' overlap",
        )
        self.refused(
            {'pipeline-alpha': '/srv/runs/a', 'pipeline-beta': '/srv/runs/a'},
            'overlap',
        )
        self.refused(
            {'pipeline-alpha': '/srv/runs/a', 'pipeline-beta': '/srv/runs'},
            "'pipeline-alpha' and 'pipeline-beta' overlap",
        )

    def test_a_root_holding_the_worktree_root(self) -> None:
        for root in ('/srv', '/srv/worktrees'):
            with self.subTest(root=root):
                self.refused(
                    {'pipeline-alpha': root}, 'holds the worktree root'
                )


class _Tree(unittest.TestCase):
    """A worktree root holding two projects' run roots."""

    def setUp(self) -> None:
        top = tempfile.mkdtemp(prefix='mounts-')
        self.addCleanup(shutil.rmtree, top, True)
        self.top = os.path.realpath(top)
        self.wt = os.path.join(self.top, 'wt')
        self.alpha = os.path.join(self.wt, 'runs', 'alpha')
        self.beta = os.path.join(self.top, 'beta-runs')
        self.alpha_tree = self.make(self.alpha, 'r1', 'impl')
        self.beta_tree = self.make(self.beta, 'r1', 'impl')
        self.swarm = self.make(self.wt, 'swarm-a')
        self.roots = {'pipeline-alpha': self.alpha, 'pipeline-beta': self.beta}

    @staticmethod
    def make(*parts: str) -> str:
        path = os.path.join(*parts)
        os.makedirs(path, exist_ok=True)
        return path

    def mounts(self, owner: str | None = None, *, bound: bool = True,
               payload: Mapping[str, object] | None = None) -> SessionMounts:
        mounts = SessionMounts(self.wt, self.roots)
        if bound:
            mounts.bind(lambda: payload if owner is None else {'user': owner})
        return mounts

    def refused(self, mounts: SessionMounts, path: str, words: str) -> None:
        with self.assertRaises(click.ClickException) as caught:
            mounts.resolve(path)
        self.assertIn(words, caught.exception.message)


class TestARunnersSession(_Tree):
    def test_it_mounts_its_own_worktree(self) -> None:
        self.assertEqual(
            self.mounts('pipeline-alpha').resolve(self.alpha_tree),
            self.alpha_tree,
        )

    def test_a_run_root_outside_the_worktree_root(self) -> None:
        self.assertEqual(
            self.mounts('pipeline-beta').resolve(self.beta_tree),
            self.beta_tree,
        )

    def test_not_another_projects(self) -> None:
        self.refused(
            self.mounts('pipeline-alpha'), self.beta_tree,
            "not under the run root of 'pipeline-alpha'",
        )

    def test_not_elsewhere_under_the_worktree_root(self) -> None:
        self.refused(
            self.mounts('pipeline-alpha'), self.swarm,
            'the only folder its sessions may mount',
        )

    def test_not_its_run_root_itself(self) -> None:
        self.refused(self.mounts('pipeline-alpha'), self.alpha, 'not under')

    def test_not_through_a_link_in_its_own_root(self) -> None:
        link = os.path.join(self.alpha, 'r1', 'borrowed')
        os.symlink(self.beta_tree, link)
        self.refused(self.mounts('pipeline-alpha'), link, 'not under')

    def test_a_run_root_written_through_a_link(self) -> None:
        link = os.path.join(self.top, 'alpha-link')
        os.symlink(self.alpha, link)
        self.roots['pipeline-alpha'] = link
        self.assertEqual(
            self.mounts('pipeline-alpha').resolve(
                os.path.join(link, 'r1', 'impl')
            ),
            self.alpha_tree,
        )
        self.refused(self.mounts('alice'), self.alpha_tree,
                     "in the run root of 'pipeline-alpha'")

    def test_not_by_climbing_out(self) -> None:
        climb = os.path.join(self.alpha_tree, *['..'] * 4, 'swarm-a')
        self.refused(self.mounts('pipeline-alpha'), climb, 'not under')


class TestAnyOtherSession(_Tree):
    def test_it_mounts_under_the_worktree_root_as_before(self) -> None:
        self.assertEqual(
            self.mounts('alice').resolve(self.swarm), self.swarm
        )

    def test_not_in_a_run_root(self) -> None:
        self.refused(
            self.mounts('alice'), self.alpha_tree,
            "in the run root of 'pipeline-alpha'; a session of 'alice'",
        )

    def test_not_outside_the_worktree_root(self) -> None:
        self.refused(
            self.mounts('alice'), self.beta_tree,
            "in the run root of 'pipeline-beta'",
        )


class TestAnOwnerItCannotLearn(_Tree):
    def test_no_resolver_was_bound(self) -> None:
        self.refused(
            self.mounts(bound=False), self.swarm,
            'cannot tell which account this session belongs to',
        )

    def test_the_resolver_names_no_one(self) -> None:
        for payload in (None, {}, {'user': ''}, {'user': 7}):
            with self.subTest(payload=payload):
                self.refused(
                    self.mounts(payload=payload), self.swarm,
                    'cannot tell which account',
                )


class TestWithoutRunRoots(_Tree):
    def test_nothing_asks_omnigent_for_the_owner(self) -> None:
        self.assertIsNone(SessionMounts(self.wt, {}).provider)
        self.assertIsNone(SbxLauncher(worktree_root=self.wt)
                          .owner_credential_provider)

    def test_any_session_mounts_under_the_worktree_root(self) -> None:
        mounts = SessionMounts(self.wt, {})
        self.assertEqual(mounts.resolve(self.alpha_tree), self.alpha_tree)


class TestOmnigentHandsOverTheOwner(_Tree):
    """Through Omnigent's own launcher binding, as a launch makes it."""

    def deployment(self) -> ManagedSandboxDeployment:
        return with_owner(ManagedSandboxDeployment.single(
            ManagedSandboxConfig(
                server_url=_SERVER_URL,
                launcher_factory=lambda: SbxLauncher(
                    worktree_root=self.wt, run_roots=self.roots,
                ),
                token_ttl_s=900,
                managed_launch_supported=True,
                provider='sbx',
            )
        ))

    def launcher(self, owner: str) -> SbxLauncher:
        deployment = self.deployment()
        built = build_owner_launcher(deployment.default, deployment, owner)
        assert isinstance(built, SbxLauncher)
        return built

    def test_a_launch_mounts_for_its_owner(self) -> None:
        launcher = self.launcher('pipeline-alpha')
        self.assertEqual(
            launcher._resolve_worktree_path(self.alpha_tree), self.alpha_tree
        )
        with self.assertRaises(click.ClickException):
            launcher._resolve_worktree_path(self.beta_tree)

    def test_another_owners_launch_does_not(self) -> None:
        with self.assertRaises(click.ClickException):
            self.launcher('pipeline-beta')._resolve_worktree_path(
                self.alpha_tree
            )

    def test_owner_credentials_already_there_are_kept(self) -> None:
        def other(user_id: str) -> dict[str, object]:
            return {'token': user_id}

        deployment = with_owner(ManagedSandboxDeployment(
            configs=self.deployment().configs,
            owner_credentials={'databricks': other},
        ))
        self.assertIs(deployment.owner_credentials['databricks'], other)
        self.assertEqual(
            deployment.owner_credentials[OWNER_PROVIDER]('pipeline-alpha'),
            owner_payload('pipeline-alpha'),
        )


class TestTheServerConfig(unittest.TestCase):
    def parse(self, sbx: dict[str, object]) -> ManagedSandboxDeployment:
        deployment = _SbxParseSandboxConfig(lambda raw: None)(
            {'provider': 'sbx', 'server_url': _SERVER_URL, 'sbx': sbx}
        )
        assert deployment is not None
        return deployment

    def test_the_deployment_hands_launchers_their_owner(self) -> None:
        deployment = self.parse({})
        self.assertEqual(
            deployment.owner_credentials[OWNER_PROVIDER]('alice'),
            {'user': 'alice'},
        )

    def test_its_launchers_get_the_run_roots(self) -> None:
        with tempfile.TemporaryDirectory() as wt:
            deployment = self.parse({
                'worktree_root': wt,
                'run_roots': {'pipeline-alpha': os.path.join(wt, 'a')},
            })
            launcher = deployment.default.launcher_factory()
        self.assertEqual(launcher.owner_credential_provider, OWNER_PROVIDER)

    def test_a_malformed_run_roots_stops_the_server(self) -> None:
        with tempfile.TemporaryDirectory() as wt, \
                self.assertRaises(ValueError):
            self.parse({'worktree_root': wt, 'run_roots': {'x': 'rel'}})
