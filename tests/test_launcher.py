"""Unit tests for :class:`sbx_omnigent.launcher.SbxLauncher`.

Pure-logic coverage — no live ``sbx``: the mount-sentinel parser, the
``worktree_root`` allowlist, the ``sbx create`` argv builder, and the
``start_host`` dispatch (mounting vs. delegating). Run with:

    .venv/bin/python -m unittest discover -s tests
"""

from __future__ import annotations

import inspect
import os
import shutil
import tempfile
import threading
import time
import unittest
from collections.abc import Sequence
from unittest import mock

import click

from sbx_omnigent import launcher as launcher_mod
from sbx_omnigent import run_image
from sbx_omnigent._compat import RepoWorkspaceLike, repo_workspace
from sbx_omnigent.launcher import _MOUNT_SENTINEL_PREFIX, SbxLauncher


def _sentinel(path: str, mode: str | None = None) -> str:
    """Build a ``git@sbxmount:`` sentinel workspace URL."""
    url = f'{_MOUNT_SENTINEL_PREFIX}{path}'
    return url if mode is None else f'{url}#{mode}'


class TestParseMountSentinel(unittest.TestCase):
    """The ``git@sbxmount:<path>#<mode>[-agy]`` splitter."""

    def test_rw_mode(self) -> None:
        path, mode, agy = SbxLauncher._parse_mount_sentinel(
            f'{_MOUNT_SENTINEL_PREFIX}/srv/worktrees/a', 'rw'
        )
        self.assertEqual(path, '/srv/worktrees/a')
        self.assertEqual(mode, 'rw')
        self.assertFalse(agy)

    def test_ro_mode(self) -> None:
        _, mode, agy = SbxLauncher._parse_mount_sentinel(
            f'{_MOUNT_SENTINEL_PREFIX}/srv/worktrees/a', 'ro'
        )
        self.assertEqual(mode, 'ro')
        self.assertFalse(agy)

    def test_missing_fragment_defaults_to_rw(self) -> None:
        _, mode, agy = SbxLauncher._parse_mount_sentinel(
            f'{_MOUNT_SENTINEL_PREFIX}/srv/worktrees/a', None
        )
        self.assertEqual(mode, 'rw')
        self.assertFalse(agy)

    def test_agy_suffix_rw(self) -> None:
        path, mode, agy = SbxLauncher._parse_mount_sentinel(
            f'{_MOUNT_SENTINEL_PREFIX}/srv/worktrees/a', 'rw-agy'
        )
        self.assertEqual((path, mode), ('/srv/worktrees/a', 'rw'))
        self.assertTrue(agy)

    def test_agy_suffix_ro(self) -> None:
        _, mode, agy = SbxLauncher._parse_mount_sentinel(
            f'{_MOUNT_SENTINEL_PREFIX}/srv/worktrees/a', 'ro-agy'
        )
        self.assertEqual(mode, 'ro')
        self.assertTrue(agy)

    def test_empty_path_rejected(self) -> None:
        with self.assertRaises(click.ClickException):
            SbxLauncher._parse_mount_sentinel(_MOUNT_SENTINEL_PREFIX, 'rw')

    def test_bad_mode_rejected(self) -> None:
        with self.assertRaises(click.ClickException):
            SbxLauncher._parse_mount_sentinel(
                f'{_MOUNT_SENTINEL_PREFIX}/srv/worktrees/a', 'zz'
            )


class TestResolveWorktreePath(unittest.TestCase):
    """The ``worktree_root`` allowlist (the mount choke point)."""

    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix='wt-root-')
        self.outside = tempfile.mkdtemp(prefix='wt-out-')
        self.swarm = os.path.join(self.root, 'swarm-a')
        os.mkdir(self.swarm)
        self.launcher = SbxLauncher(worktree_root=self.root)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)
        shutil.rmtree(self.outside, ignore_errors=True)

    def test_valid_subdir_returns_realpath(self) -> None:
        resolved = self.launcher._resolve_worktree_path(self.swarm)
        self.assertEqual(resolved, os.path.realpath(self.swarm))

    def test_root_itself_rejected(self) -> None:
        with self.assertRaises(click.ClickException):
            self.launcher._resolve_worktree_path(self.root)

    def test_path_outside_root_rejected(self) -> None:
        with self.assertRaises(click.ClickException):
            self.launcher._resolve_worktree_path(self.outside)

    def test_dotdot_escape_rejected(self) -> None:
        escape = os.path.join(self.swarm, '..', '..')
        with self.assertRaises(click.ClickException):
            self.launcher._resolve_worktree_path(escape)

    def test_symlink_out_rejected(self) -> None:
        link = os.path.join(self.root, 'evil')
        os.symlink(self.outside, link)
        with self.assertRaises(click.ClickException):
            self.launcher._resolve_worktree_path(link)

    def test_nonexistent_rejected(self) -> None:
        with self.assertRaises(click.ClickException):
            self.launcher._resolve_worktree_path(
                os.path.join(self.root, 'nope')
            )

    def test_unset_root_rejected(self) -> None:
        with self.assertRaises(click.ClickException):
            SbxLauncher(worktree_root=None)._resolve_worktree_path(self.swarm)


class TestCreateSandboxCommand(unittest.TestCase):
    """The ``sbx create shell`` argv builder."""

    def test_coder_single_rw_workspace(self) -> None:
        cmd = SbxLauncher(image='img:1')._create_sandbox_command(
            'box', ['/srv/worktrees/a'], 'img:1'
        )
        self.assertEqual(
            cmd,
            [
                'sbx',
                'create',
                'shell',
                '/srv/worktrees/a',
                '--template',
                'img:1',
                '--name',
                'box',
                '--quiet',
            ],
        )

    def test_a_local_template_is_not_pulled(self) -> None:
        local = 'localhost/omni-sbx-p:0123456789abcdef'
        cmd = SbxLauncher(image='img:1')._create_sandbox_command(
            'box', ['/w'], local
        )
        self.assertEqual(
            cmd[4:8],
            ['--template', 'localhost/omni-sbx-p:0123456789abcdef',
             '--pull', 'never'],
        )

    def test_reviewer_ro_suffix_is_literal_arg(self) -> None:
        cmd = SbxLauncher(image='img:1')._create_sandbox_command(
            'box', ['/scratch', '/srv/worktrees/a:ro'], 'img:1'
        )
        # The ``:ro`` rides as its own literal argv entry — never a
        # shell token that word-splitting or a zsh modifier could eat.
        self.assertIn('/srv/worktrees/a:ro', cmd)
        self.assertEqual(cmd[3:5], ['/scratch', '/srv/worktrees/a:ro'])

    def test_optional_flags_appended(self) -> None:
        cmd = SbxLauncher(
            image='img:1', profile='p', cpus=4, memory='8g'
        )._create_sandbox_command('box', ['/w'], 'img:1')
        self.assertEqual(
            cmd[-6:],
            ['--profile', 'p', '--cpus', '4', '--memory', '8g'],
        )


class TestProxyForwarding(unittest.TestCase):
    """Forwarding sbx's proxy env to the runner/harness."""

    def test_server_host_extracted_from_command(self) -> None:
        cmd = (
            'OMNIGENT_HOST_TOKEN=t omnigent host --server '
            "'http://host.docker.internal:6767'"
        )
        self.assertEqual(
            SbxLauncher._server_host_from_command(cmd),
            'host.docker.internal',
        )

    def test_server_host_none_when_absent(self) -> None:
        self.assertIsNone(
            SbxLauncher._server_host_from_command('omnigent host')
        )

    def test_assignments_pass_through_proxy_names(self) -> None:
        got = SbxLauncher()._proxy_launch_assignments(
            'omnigent host --server http://remote.example:8443'
        )
        joined = ' '.join(got)
        self.assertIn('OMNIGENT_RUNNER_ENV_PASSTHROUGH=', joined)
        for name in ('HTTPS_PROXY', 'NO_PROXY', 'NODE_USE_ENV_PROXY'):
            self.assertIn(name, joined)

    def test_no_proxy_keeps_server_and_locals_direct(self) -> None:
        got = SbxLauncher()._proxy_launch_assignments(
            'omnigent host --server http://remote.example:8443'
        )
        no_proxy = next(a for a in got if a.startswith('NO_PROXY='))
        for host in (
            'localhost',
            'host.docker.internal',
            'harness.local',
            'remote.example',
        ):
            self.assertIn(host, no_proxy)

    def test_no_proxy_excludes_credential_hosts(self) -> None:
        # api.anthropic.com must NOT be bypassed — it needs the proxy
        # for credential injection.
        got = SbxLauncher()._proxy_launch_assignments(
            'omnigent host --server http://host.docker.internal:6767'
        )
        no_proxy = next(a for a in got if a.startswith('NO_PROXY='))
        self.assertNotIn('anthropic', no_proxy)


class TestStartHostDispatch(unittest.TestCase):
    """``start_host`` routes sentinel vs. non-sentinel correctly."""

    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix='wt-root-')
        self.swarm = os.path.join(self.root, 'swarm-a')
        os.mkdir(self.swarm)
        self.real = os.path.realpath(self.swarm)
        self.launcher = SbxLauncher(worktree_root=self.root)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def _run(
        self,
        *,
        repos: Sequence[RepoWorkspaceLike] = (),
        repo_url: str | None = None,
        repo_branch: str | None = None,
        repo_name: str | None = None,
    ) -> str:
        return self.launcher.start_host(
            'box',
            token='t',
            host_id='h',
            host_name='n',
            server_url='http://x:6767',
            repos=repos,
            repo_url=repo_url,
            repo_branch=repo_branch,
            repo_name=repo_name,
        )

    def test_sentinel_rw_mounts_worktree(self) -> None:
        with (
            mock.patch.object(self.launcher, '_create_sandbox') as cs,
            mock.patch.object(self.launcher, '_launch_host') as lh,
            mock.patch.object(self.launcher, '_seed_claude_settings'),
        ):
            ws = self._run(repo_url=_sentinel(self.swarm), repo_branch='rw')
        cs.assert_called_once_with(
            'box', [self.real], image=self.launcher._image,
            worktree=self.real,
        )
        lh.assert_called_once()
        self.assertEqual(ws, self.real)

    def test_sentinel_ro_adds_scratch_and_ro_suffix(self) -> None:
        with (
            mock.patch.object(self.launcher, '_create_sandbox') as cs,
            mock.patch.object(self.launcher, '_launch_host'),
            mock.patch.object(
                self.launcher, '_make_scratch', return_value='/scratch'
            ),
            mock.patch.object(self.launcher, '_seed_claude_settings'),
        ):
            ws = self._run(repo_url=_sentinel(self.swarm), repo_branch='ro')
        cs.assert_called_once_with(
            'box', ['/scratch', f'{self.real}:ro'],
            image=self.launcher._image, worktree=self.real,
        )
        self.assertEqual(ws, self.real)

    def test_a_seeded_sentinel_is_refused(self) -> None:
        # Only a runner from before reviewers built on their own disk
        # (#144) sends one. Even with its scratch in place, the
        # reviewer is not booted on a build directory from the host.
        os.makedirs(f'{self.real}.seed-0123456789ab')
        with (
            mock.patch.object(self.launcher, '_create_sandbox') as cs,
            mock.patch.object(self.launcher, '_launch_host'),
            mock.patch.object(
                self.launcher, '_make_scratch', return_value='/scratch'
            ),
            mock.patch.object(self.launcher, '_seed_claude_settings'),
        ):
            with self.assertRaises(click.ClickException):
                self._run(
                    repo_url=_sentinel(self.swarm),
                    repo_branch='ro.0123456789ab',
                )
        cs.assert_not_called()

    def _seeded_model(self, repo_branch: str) -> object:
        with (
            mock.patch.object(self.launcher, '_create_sandbox'),
            mock.patch.object(self.launcher, '_launch_host'),
            mock.patch.object(
                self.launcher, '_make_scratch', return_value='/scratch'
            ),
            mock.patch.object(self.launcher, '_seed_claude_settings') as seed,
        ):
            self._run(repo_url=_sentinel(self.swarm), repo_branch=repo_branch)
        return seed.call_args.kwargs.get('model')

    def test_a_claude_vms_model_reaches_its_settings(self) -> None:
        self.assertEqual(
            self._seeded_model('ro/claude-mythos-5-2'), 'claude-mythos-5-2'
        )

    def test_the_model_does_not_change_the_mount(self) -> None:
        with (
            mock.patch.object(self.launcher, '_create_sandbox') as cs,
            mock.patch.object(self.launcher, '_launch_host'),
            mock.patch.object(
                self.launcher, '_make_scratch', return_value='/scratch'
            ),
            mock.patch.object(self.launcher, '_seed_claude_settings'),
        ):
            self._run(
                repo_url=_sentinel(self.swarm),
                repo_branch='ro/claude-mythos-5-2',
            )
        cs.assert_called_once_with(
            'box', ['/scratch', f'{self.real}:ro'],
            image=self.launcher._image, worktree=self.real,
        )

    def test_without_a_model_nothing_is_put_in_the_slot(self) -> None:
        self.assertIsNone(self._seeded_model('rw'))

    def test_a_model_on_a_codex_or_agy_sentinel_is_refused(self) -> None:
        for branch in ('rw-codex/gpt-6', 'ro-agy/gemini-4'):
            with self.subTest(branch=branch):
                with self.assertRaises(click.ClickException):
                    self._seeded_model(branch)

    def test_a_malformed_model_is_refused(self) -> None:
        with self.assertRaises(click.ClickException):
            self._seeded_model('rw/claude..x')

    def _booted(self, worktree: str) -> str:
        """:returns: The image the session at *worktree* boots."""
        with (
            mock.patch.object(self.launcher, '_create_sandbox') as cs,
            mock.patch.object(self.launcher, '_launch_host'),
            mock.patch.object(self.launcher, '_seed_claude_settings'),
        ):
            self._run(repo_url=_sentinel(worktree), repo_branch='rw')
        return cs.call_args.kwargs['image']

    def _node(self) -> tuple[str, str]:
        """:returns: A run's folder, and one node's worktree in it."""
        run = os.path.join(self.root, 'runs', 'p', 'r1')
        node = os.path.join(run, 'nodes', 'build')
        os.makedirs(node)
        return run, node

    def test_a_swarm_boots_the_configured_image(self) -> None:
        self.assertEqual(self._booted(self.swarm), self.launcher._image)

    def test_a_run_node_boots_its_runs_image(self) -> None:
        run, node = self._node()
        with open(os.path.join(run, run_image.RECORD), 'w') as fh:
            fh.write(run_image.render('localhost/omni-sbx-p:0123456789abcdef'))
        self.assertEqual(
            self._booted(node), 'localhost/omni-sbx-p:0123456789abcdef'
        )

    def test_a_bad_record_fails_the_launch_before_any_vm(self) -> None:
        run, node = self._node()
        with open(os.path.join(run, run_image.RECORD), 'w') as fh:
            fh.write('{"image": "ghcr.io/x/host:1"}')
        with (
            mock.patch.object(self.launcher, '_create_sandbox') as cs,
            self.assertRaises(click.ClickException),
        ):
            self._run(repo_url=_sentinel(node), repo_branch='rw')
        cs.assert_not_called()

    def test_non_sentinel_repo_url_delegates(self) -> None:
        with (
            mock.patch.object(self.launcher, '_create_sandbox') as cs,
            mock.patch.object(
                self.launcher, '_make_scratch', return_value='/scratch'
            ),
            mock.patch(
                'sbx_omnigent.launcher.ExecModelHostLauncher.start_host',
                return_value='/root/workspace/repo',
            ) as base,
        ):
            ws = self._run(
                repo_url='git@github.com:org/repo.git',
                repo_branch='main',
                repo_name='repo',
            )
        cs.assert_called_once_with('box', ['/scratch'])
        base.assert_called_once()
        self.assertEqual(ws, '/root/workspace/repo')

    def test_none_workspace_delegates(self) -> None:
        with (
            mock.patch.object(self.launcher, '_create_sandbox') as cs,
            mock.patch.object(
                self.launcher, '_make_scratch', return_value='/scratch'
            ),
            mock.patch(
                'sbx_omnigent.launcher.ExecModelHostLauncher.start_host',
                return_value='/root/workspace',
            ),
        ):
            ws = self._run(repo_url=None)
        cs.assert_called_once_with('box', ['/scratch'])
        self.assertEqual(ws, '/root/workspace')


class TestCreateStagger(unittest.TestCase):
    """``_create_sandbox`` serialization + inter-create settle gap."""

    def setUp(self) -> None:
        # Module-global holder; reset so each test starts fresh.
        self._saved = launcher_mod._LAST_CREATE_DONE[0]
        launcher_mod._LAST_CREATE_DONE[0] = 0.0

    def tearDown(self) -> None:
        launcher_mod._LAST_CREATE_DONE[0] = self._saved

    def _launcher(self, stagger: float) -> SbxLauncher:
        return SbxLauncher(image='img:1', provision_stagger_s=stagger)

    def test_negative_stagger_clamped_to_zero(self) -> None:
        self.assertEqual(self._launcher(-5.0)._provision_stagger_s, 0.0)

    def test_first_create_waits_nothing(self) -> None:
        launcher = self._launcher(2.0)
        with mock.patch('sbx_omnigent.launcher.time.sleep') as sl:
            launcher._await_create_stagger()
        sl.assert_not_called()

    def test_gap_enforced_between_back_to_back(self) -> None:
        launcher = self._launcher(2.0)
        launcher_mod._LAST_CREATE_DONE[0] = 100.0
        with (
            mock.patch(
                'sbx_omnigent.launcher.time.monotonic', return_value=100.5
            ),
            mock.patch('sbx_omnigent.launcher.time.sleep') as sl,
        ):
            launcher._await_create_stagger()
        sl.assert_called_once()
        self.assertAlmostEqual(sl.call_args.args[0], 1.5, places=6)

    def test_no_sleep_when_gap_already_elapsed(self) -> None:
        launcher = self._launcher(2.0)
        launcher_mod._LAST_CREATE_DONE[0] = 100.0
        with (
            mock.patch(
                'sbx_omnigent.launcher.time.monotonic', return_value=105.0
            ),
            mock.patch('sbx_omnigent.launcher.time.sleep') as sl,
        ):
            launcher._await_create_stagger()
        sl.assert_not_called()

    def test_zero_stagger_never_sleeps(self) -> None:
        launcher = self._launcher(0.0)
        launcher_mod._LAST_CREATE_DONE[0] = 100.0
        with (
            mock.patch(
                'sbx_omnigent.launcher.time.monotonic', return_value=100.1
            ),
            mock.patch('sbx_omnigent.launcher.time.sleep') as sl,
        ):
            launcher._await_create_stagger()
        sl.assert_not_called()

    def test_create_stamps_last_done(self) -> None:
        launcher = self._launcher(0.0)
        with (
            mock.patch.object(launcher, '_run_local'),
            mock.patch(
                'sbx_omnigent.launcher.time.monotonic', return_value=42.0
            ),
        ):
            launcher._create_sandbox('box', ['/w'])
        self.assertEqual(launcher_mod._LAST_CREATE_DONE[0], 42.0)

    def test_create_serialized_across_threads(self) -> None:
        # Four concurrent creates must not overlap inside _run_local —
        # the process-wide _CREATE_LOCK is what stops the sbx daemon's
        # proxy injections from racing.
        launcher = self._launcher(0.0)
        active: list[int] = []
        overlap: list[str] = []
        guard = threading.Lock()

        def fake_run_local(
            command: list[str], *, action: str, timeout_s: float
        ) -> None:
            with guard:
                active.append(1)
                if len(active) > 1:
                    overlap.append(action)
            time.sleep(0.03)  # widen the window a real race would hit
            with guard:
                active.pop()

        with mock.patch.object(
            launcher, '_run_local', side_effect=fake_run_local
        ):
            threads = [
                threading.Thread(
                    target=launcher._create_sandbox, args=(f'b{i}', ['/w'])
                )
                for i in range(4)
            ]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.assertEqual(overlap, [])


class TestEgressScoping(unittest.TestCase):
    """Per-sandbox egress allowlist derivation, gating, and wiring."""

    def test_dialback_docker_gateway_adds_localhost(self) -> None:
        self.assertEqual(
            SbxLauncher._dialback_hosts('http://host.docker.internal:6767'),
            ['host.docker.internal:6767', 'localhost:6767'],
        )

    def test_dialback_remote_defaults_https_port(self) -> None:
        self.assertEqual(
            SbxLauncher._dialback_hosts('https://omni.example.com'),
            ['omni.example.com:443'],
        )

    def test_dialback_explicit_port_no_localhost(self) -> None:
        self.assertEqual(
            SbxLauncher._dialback_hosts('http://10.0.0.5:8080'),
            ['10.0.0.5:8080'],
        )

    def test_dialback_no_hostname(self) -> None:
        self.assertEqual(SbxLauncher._dialback_hosts('garbage'), [])

    def test_apply_egress_noop_when_scoping_disabled(self) -> None:
        # Default scope_egress=False (direct/test use) → no scoped rule,
        # even with hosts configured.
        launcher = SbxLauncher(egress_allow=('api.anthropic.com',))
        with mock.patch.object(launcher, '_run_local') as rl:
            launcher._apply_egress('box', 'http://host.docker.internal:6767')
        rl.assert_not_called()

    def test_apply_egress_scopes_allow_with_dialback(self) -> None:
        launcher = SbxLauncher(
            egress_allow=('api.anthropic.com', 'oauth2.googleapis.com'),
            scope_egress=True,
        )
        with mock.patch.object(launcher, '_run_local') as rl:
            launcher._apply_egress('box', 'http://host.docker.internal:6767')
        rl.assert_called_once()
        argv = rl.call_args.args[0]
        self.assertEqual(
            argv[:6],
            ['sbx', 'policy', 'allow', 'network', '--sandbox', 'box'],
        )
        # dial-back first (both host.docker.internal + localhost), then
        # the configured hosts — the exact scoped allowlist.
        self.assertEqual(
            argv[6].split(','),
            [
                'host.docker.internal:6767',
                'localhost:6767',
                'api.anthropic.com',
                'oauth2.googleapis.com',
            ],
        )

    def test_apply_egress_empty_is_dialback_only(self) -> None:
        # scope_egress on + empty egress_allow = lock down to just the
        # mandatory server dial-back.
        launcher = SbxLauncher(egress_allow=(), scope_egress=True)
        with mock.patch.object(launcher, '_run_local') as rl:
            launcher._apply_egress('box', 'http://host.docker.internal:6767')
        rl.assert_called_once()
        self.assertEqual(
            rl.call_args.args[0][6].split(','),
            ['host.docker.internal:6767', 'localhost:6767'],
        )

    def test_start_host_scopes_egress_sentinel(self) -> None:
        root = tempfile.mkdtemp(prefix='wt-root-')
        try:
            swarm = os.path.join(root, 'swarm-a')
            os.mkdir(swarm)
            launcher = SbxLauncher(
                worktree_root=root, egress_allow=('api.anthropic.com',)
            )
            with (
                mock.patch.object(launcher, '_create_sandbox'),
                mock.patch.object(launcher, '_launch_host'),
                mock.patch.object(launcher, '_apply_egress') as ae,
                mock.patch.object(launcher, '_seed_claude_settings'),
            ):
                launcher.start_host(
                    'box',
                    token='t',
                    host_id='h',
                    host_name='n',
                    server_url='http://host.docker.internal:6767',
                    repo_url=_sentinel(swarm),
                    repo_branch='rw',
                )
            # `extra=()` is the point, not noise: a non-Codex VM must
            # gain no harness-specific reachability.
            ae.assert_called_once_with(
                'box', 'http://host.docker.internal:6767', extra=()
            )
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_start_host_scopes_egress_non_sentinel(self) -> None:
        launcher = SbxLauncher(egress_allow=('api.anthropic.com',))
        with (
            mock.patch.object(launcher, '_create_sandbox'),
            mock.patch.object(launcher, '_make_scratch', return_value='/s'),
            mock.patch.object(launcher, '_apply_egress') as ae,
            mock.patch(
                'sbx_omnigent.launcher.ExecModelHostLauncher.start_host',
                return_value='/ws',
            ),
        ):
            launcher.start_host(
                'box',
                token='t',
                host_id='h',
                host_name='n',
                server_url='http://host.docker.internal:6767',
                repo_url=None,
            )
        ae.assert_called_once_with('box', 'http://host.docker.internal:6767')


class TestStartHostRepoSequenceShape(unittest.TestCase):
    """The ``repos=`` call shape newer Omnigent releases send.

    Same routing decisions as the legacy per-field shape — these
    tests exist so the two shapes cannot drift apart.
    """

    def setUp(self) -> None:
        self.root = tempfile.mkdtemp(prefix='wt-root-')
        self.swarm = os.path.join(self.root, 'swarm-a')
        os.mkdir(self.swarm)
        self.real = os.path.realpath(self.swarm)
        self.launcher = SbxLauncher(worktree_root=self.root)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def _run(
        self,
        *,
        repos: Sequence[RepoWorkspaceLike] = (),
        repo_url: str | None = None,
        repo_branch: str | None = None,
        repo_name: str | None = None,
    ) -> str:
        return self.launcher.start_host(
            'box',
            token='t',
            host_id='h',
            host_name='n',
            server_url='http://x:6767',
            repos=repos,
            repo_url=repo_url,
            repo_branch=repo_branch,
            repo_name=repo_name,
        )

    def test_sentinel_rw_mounts_worktree(self) -> None:
        repo = repo_workspace(_sentinel(self.swarm), 'rw', 'swarm-a')
        with (
            mock.patch.object(self.launcher, '_create_sandbox') as cs,
            mock.patch.object(self.launcher, '_launch_host') as lh,
            mock.patch.object(self.launcher, '_seed_claude_settings'),
        ):
            ws = self._run(repos=(repo,))
        cs.assert_called_once_with(
            'box', [self.real], image=self.launcher._image,
            worktree=self.real,
        )
        lh.assert_called_once()
        self.assertEqual(ws, self.real)

    def test_sentinel_ro_adds_scratch_and_ro_suffix(self) -> None:
        repo = repo_workspace(_sentinel(self.swarm), 'ro', 'swarm-a')
        with (
            mock.patch.object(self.launcher, '_create_sandbox') as cs,
            mock.patch.object(self.launcher, '_launch_host'),
            mock.patch.object(
                self.launcher, '_make_scratch', return_value='/scratch'
            ),
            mock.patch.object(self.launcher, '_seed_claude_settings'),
        ):
            ws = self._run(repos=(repo,))
        cs.assert_called_once_with(
            'box', ['/scratch', f'{self.real}:ro'],
            image=self.launcher._image, worktree=self.real,
        )
        self.assertEqual(ws, self.real)

    def test_non_sentinel_delegates(self) -> None:
        repo = repo_workspace('git@github.com:org/repo.git', 'main', 'repo')
        with (
            mock.patch.object(self.launcher, '_create_sandbox') as cs,
            mock.patch.object(
                self.launcher, '_make_scratch', return_value='/scratch'
            ),
            mock.patch(
                'sbx_omnigent.launcher.ExecModelHostLauncher.start_host',
                return_value='/root/workspace/repo',
            ) as base,
        ):
            ws = self._run(repos=(repo,))
        cs.assert_called_once_with('box', ['/scratch'])
        base.assert_called_once()
        self.assertEqual(ws, '/root/workspace/repo')

    def test_empty_sequence_is_an_empty_workspace(self) -> None:
        with (
            mock.patch.object(self.launcher, '_create_sandbox') as cs,
            mock.patch.object(
                self.launcher, '_make_scratch', return_value='/scratch'
            ),
            mock.patch(
                'sbx_omnigent.launcher.ExecModelHostLauncher.start_host',
                return_value='/root/workspace',
            ),
        ):
            ws = self._run(repos=())
        cs.assert_called_once_with('box', ['/scratch'])
        self.assertEqual(ws, '/root/workspace')

    def test_several_repos_refused_rather_than_silently_dropped(self) -> None:
        # This launcher does not declare ``multi_repo``, so the server
        # never sends more than one. A direct caller that does must
        # hear about it: cloning the first and discarding the rest
        # would hand the agent a workspace it cannot do the job in.
        repos = (
            repo_workspace('git@github.com:org/a.git', None, 'a'),
            repo_workspace('git@github.com:org/b.git', None, 'b'),
        )
        with self.assertRaises(click.ClickException) as caught:
            self._run(repos=repos)
        self.assertIn('one repository', str(caught.exception))

    def test_both_call_shapes_together_is_refused(self) -> None:
        repo = repo_workspace('git@github.com:org/a.git', None, 'a')
        with self.assertRaises(click.ClickException) as caught:
            self._run(repos=(repo,), repo_url='git@github.com:org/b.git')
        self.assertIn('not both', str(caught.exception))


def _upstream_repos_start_host(
    self: object,
    sandbox_id: str,
    *,
    token: str,
    host_id: str,
    host_name: str,
    server_url: str,
    repos: object = (),
    host_config: object = None,
    on_stage: object = None,
) -> str:
    """Omnigent's post-multi-repo ``start_host``, transcribed.

    Copied verbatim from ``ExecModelHostLauncher.start_host`` on
    Omnigent main so the delegation can be BOUND against it here,
    while the installed Omnigent still declares the older shape.
    Binding is the thing that actually breaks on a mismatch, so it
    is what the test asserts — not a mock that accepts anything.
    """
    return '/ws'


class TestDelegationBindsToUpstreamSignature(unittest.TestCase):
    """What we send upward must bind to the new base's parameters."""

    def _sent(
        self,
        *,
        repos: Sequence[RepoWorkspaceLike] = (),
        repo_url: str | None = None,
        repo_branch: str | None = None,
        repo_name: str | None = None,
    ) -> dict[str, object]:
        launcher = SbxLauncher()
        with (
            mock.patch.object(launcher, '_create_sandbox'),
            mock.patch.object(
                launcher, '_make_scratch', return_value='/scratch'
            ),
            mock.patch(
                'sbx_omnigent.repo_request.base_start_host_takes_repos',
                return_value=True,
            ),
            mock.patch(
                'sbx_omnigent.launcher.ExecModelHostLauncher.start_host',
                return_value='/ws',
            ) as base,
        ):
            launcher.start_host(
                'box',
                token='t',
                host_id='h',
                host_name='n',
                server_url='http://x:6767',
                repos=repos,
                repo_url=repo_url,
                repo_branch=repo_branch,
                repo_name=repo_name,
            )
        return dict(base.call_args.kwargs)

    def _assert_binds(self, sent: dict[str, object]) -> None:
        signature = inspect.signature(_upstream_repos_start_host)
        # ``self`` and the positional sandbox id the real call carries.
        signature.bind(object(), 'box', **sent)

    def test_repos_caller_binds(self) -> None:
        repo = repo_workspace('git@github.com:org/repo.git', 'main', 'repo')
        self._assert_binds(self._sent(repos=(repo,)))

    def test_legacy_caller_binds(self) -> None:
        self._assert_binds(
            self._sent(
                repo_url='git@github.com:org/repo.git',
                repo_branch='main',
                repo_name='repo',
            )
        )

    def test_empty_workspace_binds(self) -> None:
        self._assert_binds(self._sent(repos=()))

    def test_no_legacy_field_leaks_into_the_new_shape(self) -> None:
        sent = self._sent(repo_url='git@github.com:org/repo.git')
        for legacy in ('repo_url', 'repo_branch', 'repo_name'):
            self.assertNotIn(legacy, sent)


class TestBaseDelegationShape(unittest.TestCase):
    """Delegation upward uses the shape the INSTALLED base declares."""

    def setUp(self) -> None:
        self.launcher = SbxLauncher()

    def _delegate(
        self,
        *,
        takes_repos: bool,
        repos: Sequence[RepoWorkspaceLike] = (),
        repo_url: str | None = None,
        repo_branch: str | None = None,
        repo_name: str | None = None,
    ) -> mock.Mock:
        """Run the non-sentinel path and return the base-class mock."""
        with (
            mock.patch.object(self.launcher, '_create_sandbox'),
            mock.patch.object(
                self.launcher, '_make_scratch', return_value='/scratch'
            ),
            mock.patch(
                'sbx_omnigent.repo_request.base_start_host_takes_repos',
                return_value=takes_repos,
            ),
            mock.patch(
                'sbx_omnigent.launcher.ExecModelHostLauncher.start_host',
                return_value='/ws',
            ) as base,
        ):
            self.launcher.start_host(
                'box',
                token='t',
                host_id='h',
                host_name='n',
                server_url='http://x:6767',
                repos=repos,
                repo_url=repo_url,
                repo_branch=repo_branch,
                repo_name=repo_name,
            )
        return base

    def test_legacy_caller_reaches_a_repos_base(self) -> None:
        base = self._delegate(
            takes_repos=True,
            repo_url='git@github.com:org/repo.git',
            repo_branch='main',
            repo_name='repo',
        )
        sent = base.call_args.kwargs
        self.assertNotIn('repo_url', sent)
        self.assertEqual(len(sent['repos']), 1)
        self.assertEqual(sent['repos'][0].url, 'git@github.com:org/repo.git')
        self.assertEqual(sent['repos'][0].branch, 'main')
        self.assertEqual(sent['repos'][0].repo_name, 'repo')

    def test_repos_caller_reaches_a_legacy_base(self) -> None:
        repo = repo_workspace('git@github.com:org/repo.git', 'main', 'repo')
        base = self._delegate(takes_repos=False, repos=(repo,))
        sent = base.call_args.kwargs
        self.assertNotIn('repos', sent)
        self.assertEqual(sent['repo_url'], 'git@github.com:org/repo.git')
        self.assertEqual(sent['repo_branch'], 'main')
        self.assertEqual(sent['repo_name'], 'repo')

    def test_repos_pass_through_untouched_to_a_repos_base(self) -> None:
        repo = repo_workspace('git@github.com:org/repo.git', 'main', 'repo')
        base = self._delegate(takes_repos=True, repos=(repo,))
        self.assertIs(base.call_args.kwargs['repos'][0], repo)

    def test_empty_workspace_reaches_a_repos_base_as_empty(self) -> None:
        base = self._delegate(takes_repos=True, repo_url=None)
        self.assertEqual(tuple(base.call_args.kwargs['repos']), ())

    def test_empty_workspace_reaches_a_legacy_base_as_none(self) -> None:
        base = self._delegate(takes_repos=False, repos=())
        self.assertIsNone(base.call_args.kwargs['repo_url'])


if __name__ == '__main__':
    unittest.main()
