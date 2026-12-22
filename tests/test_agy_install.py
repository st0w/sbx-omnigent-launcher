"""Installing one chosen agy release in an agy VM.

``agy update`` installs whatever is newest. With agy 1.6.2, Omnigent
0.23.0's bridge mirrored nothing into the chat session, so a judge's
reply never reached the runner. With ``sbx.agy_version``
and ``sbx.agy_sha256``, the VM installs exactly that release instead,
checked against its checksum. The in-VM program runs here for real,
under dash, with stand-ins for ``curl``, ``uname`` and ``agy``.

Run: python -m unittest tests.test_agy_install
"""

from __future__ import annotations

import hashlib
import io
import shutil
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import click

from sbx_omnigent import agy, sbx_cli
from sbx_omnigent.agy_install import (
    PIN_EGRESS,
    PIN_OK_MARKER,
    AgyPin,
    build_pin_script,
    install_agy,
    resolve_pin,
)

_SHELL = '/bin/dash' if Path('/bin/dash').exists() else '/bin/sh'

_SHA = 'a' * 64

_FAKE_CURL = """#!/bin/sh
echo "$@" >> "$FAKE_LOG"
if [ -n "$FAKE_CURL_FAIL" ]; then
  echo "curl: (22) The requested URL returned error: 404" >&2
  exit 22
fi
out=
while [ $# -gt 0 ]; do
  case "$1" in -o) out="$2"; shift 2 ;; *) shift ;; esac
done
cp "$FAKE_TARBALL" "$out"
"""

_FAKE_UNAME = '#!/bin/sh\necho "${FAKE_ARCH:-x86_64}"\n'


def _program(version: str) -> bytes:
    return f'#!/bin/sh\necho "{version}"\n'.encode()


def _tarball(member: str, version: str) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode='w:gz') as tar:
        data = _program(version)
        info = tarfile.TarInfo(member)
        info.size = len(data)
        info.mode = 0o755
        tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


class _Guest:
    """A temp directory standing in for a VM with the image's agy."""

    def __init__(
        self, *, member: str = 'antigravity', ships: str = '1.5.20'
    ) -> None:
        self.root = Path(tempfile.mkdtemp(prefix='agy-pin-'))
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        for name, text in (
            ('curl', _FAKE_CURL), ('uname', _FAKE_UNAME),
        ):
            (self.bin / name).write_text(text, encoding='utf-8')
            (self.bin / name).chmod(0o755)
        self.agy = self.bin / 'agy'
        self.agy.write_bytes(_program('1.1.16'))
        self.agy.chmod(0o755)
        tarball = _tarball(member, ships)
        self.sha = hashlib.sha256(tarball).hexdigest()
        (self.root / 'agy.tar.gz').write_bytes(tarball)
        self.log = self.root / 'curl.log'
        self.env = {
            'PATH': f'{self.bin}:/usr/bin:/bin',
            'TMPDIR': str(self.root),
            'FAKE_TARBALL': str(self.root / 'agy.tar.gz'),
            'FAKE_LOG': str(self.log),
        }

    def run(
        self, pin: AgyPin, **env: str
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [_SHELL, '-c', build_pin_script(pin)],
            env={**self.env, **env}, capture_output=True, text=True,
            timeout=30, check=False,
        )

    def version(self) -> str:
        return subprocess.run(
            [str(self.agy)], capture_output=True, text=True, check=True,
        ).stdout.strip()

    def cleanup(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)


class _InGuest(unittest.TestCase):
    member = 'antigravity'
    ships = '1.5.20'

    def setUp(self) -> None:
        self.guest = _Guest(member=self.member, ships=self.ships)
        self.addCleanup(self.guest.cleanup)
        self.pin = AgyPin('1.5.20', self.guest.sha)


class TestThePinnedReleaseIsInstalled(_InGuest):
    def test_agy_reports_the_pinned_version(self) -> None:
        self.guest.run(self.pin)
        self.assertEqual(self.guest.version(), '1.5.20')

    def test_it_reports_the_versions_before_and_after(self) -> None:
        out = self.guest.run(self.pin).stdout
        self.assertIn(f'{PIN_OK_MARKER} 1.1.16 1.5.20', out)

    def test_it_downloads_that_release_over_https_only(self) -> None:
        self.guest.run(self.pin)
        args = self.guest.log.read_text(encoding='utf-8').split()
        self.assertEqual(
            args[-1],
            'https://github.com/google-antigravity/antigravity-cli/'
            'releases/download/1.5.20/agy_cli_linux_x64.tar.gz',
        )
        self.assertIn('--proto', args)
        self.assertIn('--proto-redir', args)

    def test_it_leaves_no_download_behind(self) -> None:
        self.guest.run(self.pin)
        left = {p.name for p in self.guest.root.iterdir()}
        self.assertEqual(left, {'bin', 'agy.tar.gz', 'curl.log'})


class TestAReleaseThatDoesNotCheckIsRefused(_InGuest):
    def test_a_checksum_mismatch_fails(self) -> None:
        proc = self.guest.run(AgyPin('1.5.20', _SHA))
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn('agy_sha256', proc.stdout)

    def test_the_images_agy_stays(self) -> None:
        self.guest.run(AgyPin('1.5.20', _SHA))
        self.assertEqual(self.guest.version(), '1.1.16')

    def test_a_failed_download_fails(self) -> None:
        proc = self.guest.run(self.pin, FAKE_CURL_FAIL='1')
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn('404', proc.stdout)

    def test_another_architecture_fails(self) -> None:
        proc = self.guest.run(self.pin, FAKE_ARCH='aarch64')
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn('aarch64', proc.stdout)


class TestADownloadWithoutTheProgram(_InGuest):
    member = 'something-else'

    def test_it_fails(self) -> None:
        proc = self.guest.run(self.pin)
        self.assertNotEqual(proc.returncode, 0)
        self.assertNotIn(PIN_OK_MARKER, proc.stdout)


class TestAProgramReportingAnotherVersion(_InGuest):
    ships = '1.6.2'

    def test_it_fails(self) -> None:
        proc = self.guest.run(self.pin)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn('1.6.2', proc.stdout)


class TestThePinFromTheServerConfig(unittest.TestCase):
    def test_neither_setting_is_no_pin(self) -> None:
        self.assertIsNone(resolve_pin(None, None, update=True))

    def test_both_make_a_pin(self) -> None:
        self.assertEqual(
            resolve_pin('1.5.20', _SHA, update=True), AgyPin('1.5.20', _SHA)
        )

    def test_a_checksum_in_capitals_is_read(self) -> None:
        pin = resolve_pin('1.5.20', _SHA.upper(), update=True)
        self.assertEqual(pin, AgyPin('1.5.20', _SHA))

    def test_one_without_the_other_is_refused(self) -> None:
        for version, sha in (('1.5.20', None), (None, _SHA)):
            with self.subTest(version=version), \
                    self.assertRaisesRegex(ValueError, 'go together'):
                resolve_pin(version, sha, update=True)

    def test_a_pin_needs_agy_update(self) -> None:
        with self.assertRaisesRegex(ValueError, 'agy_update'):
            resolve_pin('1.5.20', _SHA, update=False)

    def test_a_version_that_is_not_a_release_is_refused(self) -> None:
        for bad in ('1.5', 'v1.5.20', '1.5.20; rm -rf /', '', 1.5, ['1']):
            with self.subTest(version=bad), \
                    self.assertRaisesRegex(ValueError, 'agy_version'):
                resolve_pin(bad, _SHA, update=True)

    def test_a_checksum_that_is_not_one_is_refused(self) -> None:
        for bad in ('a' * 63, 'g' * 64, f'sha256:{_SHA}', "a'b", 42):
            with self.subTest(sha=bad), \
                    self.assertRaisesRegex(ValueError, 'agy_sha256'):
                resolve_pin('1.5.20', bad, update=True)


class TestPinnedEgress(unittest.TestCase):
    def test_it_is_the_release_download_and_nothing_wider(self) -> None:
        self.assertEqual(
            PIN_EGRESS, ('github.com', 'release-assets.githubusercontent.com')
        )


def _proc(rc: int = 0, stdout: str = '') -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(['sbx'], rc, stdout, '')


class TestRunningItInTheVm(unittest.TestCase):
    pin = AgyPin('1.5.20', _SHA)

    def test_a_pin_runs_the_pin_script(self) -> None:
        ok = _proc(stdout=f'{PIN_OK_MARKER} 1.1.16 1.5.20\n')
        with mock.patch.object(sbx_cli, 'run', return_value=ok) as run:
            install_agy('box', self.pin)
        self.assertEqual(
            run.call_args.args[0],
            ['sbx', 'exec', 'box', '--', 'sh', '-c',
             build_pin_script(self.pin)],
        )

    def test_it_returns_the_versions(self) -> None:
        ok = _proc(stdout=f'{PIN_OK_MARKER} 1.1.16 1.5.20\n')
        with mock.patch.object(sbx_cli, 'run', return_value=ok):
            versions = install_agy('box', self.pin)
        self.assertEqual(versions, ('1.1.16', '1.5.20'))

    def test_without_a_pin_it_updates(self) -> None:
        ok = _proc(stdout=f'{agy.UPDATE_OK_MARKER} 1.1.16 1.6.2\n')
        with mock.patch.object(sbx_cli, 'run', return_value=ok) as run:
            install_agy('box', None)
        self.assertEqual(run.call_args.args[0][-1], agy.build_update_script())

    def test_a_failed_pin_names_the_settings(self) -> None:
        failed = _proc(6, 'agy 1.5.20: the download does not match\n')
        with mock.patch.object(sbx_cli, 'run', return_value=failed), \
                self.assertRaises(click.ClickException) as caught:
            install_agy('box', self.pin)
        message = caught.exception.format_message()
        self.assertIn('sandbox.sbx.agy_version', message)
        self.assertIn('does not match', message)


if __name__ == '__main__':
    unittest.main()
