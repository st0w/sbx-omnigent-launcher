"""
Replacing an agy VM's agy before its host starts.

The host image pins agy, and an agy older than a model serves a
different one without error (see docs/HARNESS-VERSIONS.md). With
``sbx.agy_update`` on, every agy VM replaces it, in one of two ways:

* With no pin, ``agy update`` installs the newest release, so each VM
  gets whatever is newest that day. With agy 1.6.2 (2026-12-22), and
  1.6.1 before it, Omnigent 0.23.0's bridge mirrored nothing into the
  chat session: a judge's whole turn, its SELECT line included, showed
  only in the terminal pane, and the runner waited for a reply that
  never came.
* With ``sbx.agy_version`` and ``sbx.agy_sha256``, the VM downloads
  exactly that release from agy's GitHub releases, checks it against
  the checksum and installs it in the image's agy's place: the asset
  and the check the Omnigent image's own agy install uses
  (``deploy/docker/install-harness-cli.sh``).

Both values are checked here before they reach the in-VM program, so
nothing from the config is put into it unchecked.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import click

from sbx_omnigent import agy, sbx_cli

#: Where agy's releases are published, by version.
RELEASES_URL = (
    'https://github.com/google-antigravity/antigravity-cli/releases/download'
)

#: The release asset for an x86_64 VM, the only kind this host runs.
#: ``sbx.agy_sha256`` is this file's checksum.
ASSET = 'agy_cli_linux_x64.tar.gz'

#: The program inside the asset, which becomes ``agy``.
ASSET_PROGRAM = 'antigravity'

#: Hosts a pinned install reaches: the release page, then the download
#: it redirects to. Measured 2026-12-22. Used in place of
#: :data:`sbx_omnigent.google_hosts.UPDATE_EGRESS` for a pinned VM.
PIN_EGRESS: tuple[str, ...] = (
    'github.com',
    'release-assets.githubusercontent.com',
)

#: Printed by the pin program with the versions before and after.
PIN_OK_MARKER = '__omni_agy_pin_ok__'

_VERSION_RE = re.compile(r'[0-9]+\.[0-9]+\.[0-9]+')
_SHA256_RE = re.compile(r'[0-9a-fA-F]{64}')

_SETTINGS = "'sandbox.sbx.agy_version' and 'sandbox.sbx.agy_sha256'"


@dataclass(frozen=True)
class AgyPin:
    """
    One agy release, and the checksum its download must have.

    :param version: The release, such as ``1.5.20``.
    :param sha256: The lowercase hex SHA-256 of its :data:`ASSET`.
    """

    version: str
    sha256: str


def resolve_pin(
    version: object, sha256: object, *, update: bool
) -> AgyPin | None:
    """
    Resolve ``sbx.agy_version`` and ``sbx.agy_sha256``.

    :param version: Raw ``sbx.agy_version``; ``None`` for none.
    :param sha256: Raw ``sbx.agy_sha256``; ``None`` for none.
    :param update: Whether ``sbx.agy_update`` is on. A pinned agy
        replaces the image's, and signs in the way an updated one does,
        so it needs it.
    :returns: The pin, or ``None`` when neither is set.
    :raises ValueError: If only one is set, ``agy_update`` is off, the
        version is not a release number or the checksum is not 64 hex
        digits.
    """
    if version is None and sha256 is None:
        return None
    if version is None or sha256 is None:
        raise ValueError(
            f'server config {_SETTINGS} go together: the version says '
            f'which release to install, and the checksum how to know it '
            f'is that release. Set both, or neither.'
        )
    if not update:
        raise ValueError(
            f"server config {_SETTINGS} need 'sandbox.sbx.agy_update: "
            f"true': the pinned agy replaces the image's, and signs in "
            f'the way an updated one does.'
        )
    if not isinstance(version, str) or not _VERSION_RE.fullmatch(version):
        raise ValueError(
            f"server config 'sandbox.sbx.agy_version' must be an agy "
            f'release such as 1.5.20, not {version!r}.'
        )
    if not isinstance(sha256, str) or not _SHA256_RE.fullmatch(sha256):
        raise ValueError(
            f"server config 'sandbox.sbx.agy_sha256' must be the 64 hex "
            f'digits of the SHA-256 of {ASSET} in release {version}, '
            f"without a 'sha256:' prefix, not {sha256!r}."
        )
    return AgyPin(version, sha256.lower())


def build_pin_script(pin: AgyPin) -> str:
    """
    The in-VM shell program that installs *pin* in place of agy.

    Written for a minimal POSIX ``sh`` (the VM's is dash). The download
    is HTTPS only, redirects included, and is checked against the
    checksum before anything is installed; on any failure the image's
    agy stays and the program exits non-zero, saying why.

    :param pin: The release, checked by :func:`resolve_pin`.
    :returns: A ``sh -c`` program that prints :data:`PIN_OK_MARKER`
        with the versions before and after.
    """
    url = f'{RELEASES_URL}/{pin.version}/{ASSET}'
    return (
        'arch=$(uname -m)\n'
        'if [ "$arch" != x86_64 ]; then\n'
        f'  echo "agy {pin.version} is pinned by its x86_64 download, '
        'and this VM is $arch"\n'
        '  exit 5\n'
        'fi\n'
        'target=$(command -v agy) || { echo "no agy to replace"; exit 4; }\n'
        'target=$(readlink -f "$target")\n'
        'before=$(agy --version 2>/dev/null | head -n 1)\n'
        'dir=$(mktemp -d) || exit 3\n'
        'trap \'rm -rf "$dir"\' EXIT\n'
        "if ! curl -fsSL --proto '=https' --proto-redir '=https' "
        f'--max-time 300 -o "$dir/agy.tar.gz" \'{url}\' '
        '2>"$dir/err"; then\n'
        f'  echo "could not download agy {pin.version}:"\n'
        '  tail -n 5 "$dir/err"\n'
        '  exit 3\n'
        'fi\n'
        f'if ! echo \'{pin.sha256}  \'"$dir/agy.tar.gz" '
        '| sha256sum -c - >/dev/null 2>&1; then\n'
        f'  echo "agy {pin.version}: the download does not match '
        'sandbox.sbx.agy_sha256"\n'
        '  exit 6\n'
        'fi\n'
        f'if ! tar -xzf "$dir/agy.tar.gz" -C "$dir" {ASSET_PROGRAM} '
        '2>"$dir/err"; then\n'
        f'  echo "agy {pin.version}: the download holds no '
        f'{ASSET_PROGRAM} program:"\n'
        '  tail -n 5 "$dir/err"\n'
        '  exit 7\n'
        'fi\n'
        f'install -m 0755 "$dir/{ASSET_PROGRAM}" "$target" || exit 8\n'
        'after=$(agy --version 2>/dev/null | head -n 1)\n'
        f'if [ "$after" != \'{pin.version}\' ]; then\n'
        f'  echo "agy reports ${{after:-nothing}} after installing '
        f'{pin.version}"\n'
        '  exit 9\n'
        'fi\n'
        f'echo "{PIN_OK_MARKER} ${{before:-?}} $after"\n'
    )


def install_agy(name: str, pin: AgyPin | None) -> tuple[str, str]:
    """
    Replace the agy in VM *name*: the pinned release, else the newest.

    Fail-loud, like the Claude pin: a VM left on the image's agy would
    quietly serve a model nobody asked for.

    :param name: The agy sandbox.
    :param pin: The release to install; ``None`` runs ``agy update``.
    :returns: agy's versions before and after, ``?`` when unknown.
    :raises click.ClickException: If the install cannot run, fails, or
        does not say it finished.
    :raises sbx_cli.SbxNotResponding: If it does not finish within
        :data:`sbx_cli.INSTALL_TIMEOUT_S`.
    """
    if pin is None:
        script, marker = agy.build_update_script(), agy.UPDATE_OK_MARKER
        doing = 'update agy'
        remedy = (
            "Turn off 'sandbox.sbx.agy_update' to run the image's agy "
            'instead'
        )
    else:
        script, marker = build_pin_script(pin), PIN_OK_MARKER
        doing = f'install agy {pin.version}'
        remedy = f'Check {_SETTINGS}'
    try:
        proc = sbx_cli.run(
            ['sbx', 'exec', name, '--', 'sh', '-c', script],
            timeout_s=sbx_cli.INSTALL_TIMEOUT_S,
        )
    except OSError as exc:
        raise click.ClickException(
            f'failed to {doing} in {name!r}: {exc}'
        ) from exc
    out = proc.stdout or ''
    if proc.returncode != 0 or marker not in out:
        detail = (out + (proc.stderr or '')).strip()
        raise click.ClickException(
            f'failed to {doing} in {name!r} (rc={proc.returncode}). '
            f'{remedy}: {detail[-800:]}'
        )
    versions = out.split(marker, 1)[1].split()
    before, after = [*versions, '?', '?'][:2]
    return before, after
