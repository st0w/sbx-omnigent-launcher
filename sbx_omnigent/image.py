"""Build a pipeline's toolchain image into a local sbx template (#38).

Without one, every coder, reviewer and gate sandbox installs the same
toolchain at run time: on a live Rust campaign the gate's setup alone
took 12 min 52 s, on every attempt. A pipeline's ``image:`` block names
a base image and a setup; this module runs that setup once, in a
throwaway sandbox, and saves the result as a local template. Booting a
sandbox from it takes about a second.

The build: create a sandbox from the base with nothing mounted, scope
its egress like the gate's, run the setup, install any host Claude Code
plugins the image names (copied in, offline), stop the sandbox (sbx
saves only a stopped one), save it as the template, and always remove
it.
The template's name comes from
:func:`sbx_omnigent.pipeline.image_spec.image_tag`, so a changed recipe
is a new name and an unchanged one is never rebuilt.
"""

from __future__ import annotations

import fcntl
import json
import os
import secrets
import subprocess
import tempfile
from pathlib import Path
from typing import IO

import click

from sbx_omnigent import claude_plugins, sbx_cli
from sbx_omnigent.pipeline.image_spec import ImageSpec
from sbx_omnigent.pipeline.model import _sanitize
from sbx_omnigent.verify import clamp_lines, salient_tail, scrub

#: ``sbx template save``: a spike saved a 3 GB sandbox in 145 s, so a
#: management budget would call a healthy save a stuck daemon.
SAVE_TIMEOUT_S = 1800.0

#: sbx's limit on a sandbox name.
_NAME_MAX = 56

#: How much of a failed setup's output the error carries.
_OUTPUT_TAIL = 6000

#: Held, exclusively, by whichever runner is building the image.
#: Another runner of the same pipeline waits on it rather than building
#: the image twice.
BUILD_LOCK_FILE = '.sbx-omnigent-image.lock'


class ImageError(Exception):
    """The pipeline image could not be checked for or built."""


def try_build_lock(worktree_root: str) -> IO[str] | None:
    """
    Take the build lock if nobody holds it.

    :param worktree_root: The server's ``sbx.worktree_root``.
    :returns: The open lock file, held until
        :func:`release_build_lock`; ``None`` when another process holds
        it.
    """
    handle = _open_lock(worktree_root)
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return None
    return handle


def acquire_build_lock(worktree_root: str) -> IO[str]:
    """
    Take the build lock, waiting for whoever holds it.

    :param worktree_root: The server's ``sbx.worktree_root``.
    :returns: The open lock file, held until :func:`release_build_lock`.
    """
    handle = _open_lock(worktree_root)
    fcntl.flock(handle, fcntl.LOCK_EX)
    return handle


def release_build_lock(handle: IO[str]) -> None:
    """
    Release a lock from :func:`try_build_lock`.

    :param handle: The open lock file.
    """
    try:
        fcntl.flock(handle, fcntl.LOCK_UN)
    finally:
        handle.close()


def _open_lock(worktree_root: str) -> IO[str]:
    os.makedirs(worktree_root, exist_ok=True)
    # Held across calls and closed by release_build_lock, so not a
    # `with` block.
    return open(
        os.path.join(worktree_root, BUILD_LOCK_FILE), 'a', encoding='utf-8'
    )


def ensure_image(
    *,
    tag: str,
    spec: ImageSpec,
    name: str,
    egress: tuple[str, ...],
    worktree_root: str,
    held: IO[str] | None = None,
) -> bool:
    """
    Build *tag* unless it exists, one builder at a time.

    Waits for the build lock (or uses *held*, already taken), then
    checks again: whoever held it may have just built the image.

    :param tag: The template name.
    :param spec: The pipeline's ``image:`` block.
    :param name: The build sandbox's name, from :func:`build_box_name`.
    :param egress: Hosts the build may reach.
    :param worktree_root: Where the lock lives.
    :param held: The lock, when the caller already holds it; released
        here either way.
    :returns: ``True`` when this call built it, ``False`` when it was
        already there.
    :raises ImageError: If the build fails.
    """
    handle = held if held is not None else acquire_build_lock(worktree_root)
    try:
        if image_built(tag):
            return False
        build_image(tag=tag, spec=spec, name=name, egress=egress)
        return True
    finally:
        release_build_lock(handle)


def build_box_name(pipeline_name: str) -> str:
    """
    A unique sbx name for one image build's sandbox.

    Random-suffixed, so a box a killed build left behind never blocks
    the next one.

    :param pipeline_name: The pipeline's name.
    :returns: e.g. ``"image-build-discover-3fa2c1"``.
    """
    suffix = secrets.token_hex(3)
    stem = f'image-build-{_sanitize(pipeline_name)}'
    return f'{stem[: _NAME_MAX - len(suffix) - 1].rstrip("-")}-{suffix}'


def image_built(tag: str, *, runner: sbx_cli.Runner | None = None) -> bool:
    """
    Whether sbx's local template store holds *tag*.

    :param tag: The full template name, e.g.
        ``localhost/omni-sbx-demo:0123456789abcdef``.
    :param runner: Subprocess runner (injected in tests).
    :returns: ``True`` when the template exists.
    :raises ImageError: If sbx cannot list its templates, or its
        listing cannot be read.
    """
    proc = _sbx(
        ['sbx', 'template', 'ls', '--json'],
        timeout_s=sbx_cli.MANAGE_TIMEOUT_S,
        failure='could not list the sbx templates',
        runner=runner,
    )
    try:
        listing = json.loads(proc.stdout or '')
    except ValueError as exc:
        raise ImageError(
            f'could not read the sbx template listing: {exc}'
        ) from exc
    if not isinstance(listing, dict):
        raise ImageError('could not read the sbx template listing')
    images = listing.get('images') or []
    if not isinstance(images, list):
        raise ImageError('could not read the sbx template listing')
    for entry in images:
        if not isinstance(entry, dict):
            raise ImageError('could not read the sbx template listing')
        if f'{entry.get("repository")}:{entry.get("tag")}' == tag:
            return True
    return False


def build_image(
    *,
    tag: str,
    spec: ImageSpec,
    name: str,
    egress: tuple[str, ...],
    runner: sbx_cli.Runner | None = None,
) -> None:
    """
    Build *spec* into the local template *tag*.

    Runs ``image.setup``, then installs ``image.claude_plugins`` from
    the host's own installs (see :func:`_install_plugins`).

    :param tag: The template name to save as.
    :param spec: The pipeline's ``image:`` block.
    :param name: The build sandbox's name, from :func:`build_box_name`.
    :param egress: Hosts the build may reach; the gate's list, so the
        setup can reach what ``verify.setup`` could. Empty adds no rule.
    :param runner: Subprocess runner (injected in tests).
    :raises ImageError: If any step fails; nothing is saved, and the
        build sandbox is removed.
    """
    create = [
        'sbx', 'create', 'shell', '--template', spec.base,
        '--name', name, '--quiet',
    ]
    if spec.cpus is not None:
        create += ['--cpus', str(spec.cpus)]
    if spec.memory:
        create += ['--memory', spec.memory]
    try:
        _sbx(
            create,
            timeout_s=sbx_cli.CREATE_TIMEOUT_S,
            failure=f'could not create the image build sandbox {name!r}',
            runner=runner,
        )
        if egress:
            _sbx(
                [
                    'sbx', 'policy', 'allow', 'network',
                    '--sandbox', name, ','.join(egress),
                ],
                timeout_s=sbx_cli.MANAGE_TIMEOUT_S,
                failure=f'could not scope egress for {name!r}',
                runner=runner,
            )
        _run_setup(name, spec, runner)
        if spec.claude_plugins:
            _install_plugins(name, spec.claude_plugins, runner)
        _sbx(
            ['sbx', 'stop', name],
            timeout_s=sbx_cli.MANAGE_TIMEOUT_S,
            failure=f'could not stop the image build sandbox {name!r}',
            runner=runner,
        )
        _sbx(
            ['sbx', 'template', 'save', name, tag],
            timeout_s=SAVE_TIMEOUT_S,
            failure=f'could not save the image as {tag!r}',
            runner=runner,
        )
    finally:
        _remove(name, runner)


def _install_plugins(
    name: str, plugin_ids: tuple[str, ...], runner: sbx_cli.Runner | None
) -> None:
    """
    Install host Claude Code plugins in the build sandbox, offline.

    Each plugin is copied from the host's own install into a local
    marketplace (:func:`claude_plugins.stage_marketplace`), the
    marketplace is copied into the sandbox's home, and Claude Code adds
    it and installs each plugin from it. The VMs can't reach the
    marketplaces' hosts, and only what the user already installed on
    the host is copied.

    :param name: The build sandbox.
    :param plugin_ids: ``image.claude_plugins``.
    :param runner: Subprocess runner (injected in tests).
    :raises ImageError: If a plugin can't be found, copied, added or
        installed.
    """
    try:
        plugins = [claude_plugins.resolve(pid) for pid in plugin_ids]
    except claude_plugins.PluginError as exc:
        raise ImageError(str(exc)) from exc
    with tempfile.TemporaryDirectory(prefix='omni-sbx-plugins-') as tmp:
        staged = claude_plugins.stage_marketplace(plugins, Path(tmp))
        _sbx(
            ['sbx', 'cp', str(staged), f'{name}:/root/'],
            timeout_s=sbx_cli.MANAGE_TIMEOUT_S,
            failure='could not copy the Claude Code plugins into the build',
            runner=runner,
        )
    market = f'/root/{claude_plugins.STAGED_MARKETPLACE}'
    _sbx(
        ['sbx', 'exec', name, '--', 'claude', 'plugin', 'marketplace',
         'add', market],
        timeout_s=sbx_cli.INSTALL_TIMEOUT_S,
        failure='could not add the staged Claude Code plugin marketplace',
        runner=runner,
    )
    for plugin in plugins:
        _sbx(
            ['sbx', 'exec', name, '--', 'claude', 'plugin', 'install',
             claude_plugins.staged_id(plugin)],
            timeout_s=sbx_cli.INSTALL_TIMEOUT_S,
            failure=f'could not install the Claude Code plugin '
            f'{plugin.plugin_id}',
            runner=runner,
        )


def _run_setup(
    name: str, spec: ImageSpec, runner: sbx_cli.Runner | None
) -> None:
    """
    Run ``image.setup`` in the build sandbox, or raise.

    :param name: The build sandbox.
    :param spec: The image block.
    :param runner: Subprocess runner (injected in tests).
    :raises ImageError: If the setup exits non-zero or runs past its
        timeout.
    """
    try:
        proc = sbx_cli.run(
            ['sbx', 'exec', name, '--', 'sh', '-c', f'set -e\n{spec.setup}'],
            timeout_s=spec.timeout_s,
            runner=runner,
        )
    except sbx_cli.SbxNotResponding as exc:
        # The setup is the project's program, not a daemon call: past
        # its budget, it is the setup that is too slow or stuck.
        raise ImageError(
            f'image.setup did not finish within {spec.timeout_s:.0f}s; '
            f'raise image.timeout if it needs longer'
        ) from exc
    except OSError as exc:
        raise ImageError(f'could not run image.setup: {exc}') from exc
    if proc.returncode != 0:
        combined = ((proc.stdout or '') + (proc.stderr or '')).strip()
        raise ImageError(
            f'image.setup failed (exit {proc.returncode}); nothing was '
            f'saved. Its output:\n'
            + salient_tail(clamp_lines(scrub(combined)), _OUTPUT_TAIL)
        )


def _sbx(
    argv: list[str],
    *,
    timeout_s: float,
    failure: str,
    runner: sbx_cli.Runner | None,
) -> subprocess.CompletedProcess[str]:
    """
    Run one ``sbx`` management call for the build, or raise.

    :param argv: The ``sbx`` argv.
    :param timeout_s: Budget in seconds.
    :param failure: What could not be done; the error starts with it.
    :param runner: Subprocess runner (injected in tests).
    :returns: The finished process.
    :raises ImageError: If it hangs, cannot run, or exits non-zero.
    """
    try:
        proc = sbx_cli.run(argv, timeout_s=timeout_s, runner=runner)
    except (sbx_cli.SbxNotResponding, OSError) as exc:
        raise ImageError(f'{failure}: {exc}') from exc
    if proc.returncode != 0:
        raise ImageError(
            f'{failure} (rc={proc.returncode}): '
            f'{(proc.stderr or "").strip()}'
        )
    return proc


def _remove(name: str, runner: sbx_cli.Runner | None) -> None:
    """
    Remove the build sandbox, saying so if it cannot be removed.

    :param name: The build sandbox.
    :param runner: Subprocess runner (injected in tests).
    """
    try:
        proc = sbx_cli.run(
            ['sbx', 'rm', '--force', name],
            timeout_s=sbx_cli.MANAGE_TIMEOUT_S,
            runner=runner,
        )
        problem = (
            f'rc={proc.returncode}: {(proc.stderr or "").strip()}'
            if proc.returncode != 0
            else None
        )
    except (sbx_cli.SbxNotResponding, OSError) as exc:
        problem = str(exc)
    if problem is not None:
        click.echo(
            f'[image] WARNING: could not remove the build sandbox '
            f'{name!r} ({problem}). Remove it with: sbx rm --force {name}',
            err=True,
        )
