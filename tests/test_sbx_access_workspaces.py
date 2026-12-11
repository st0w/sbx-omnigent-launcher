"""Reading what each sandbox mounts from ``sbx ls --json``."""

from __future__ import annotations

import json
import subprocess
import unittest

from sbx_omnigent.sbx_access.workspaces import WorkspacesError, workspaces_of

_LISTED = {
    'sandboxes': [
        {
            'name': 'agy-auth-trusted',
            'status': 'stopped',
            'workspaces': ['/tmp/agy-auth-trusted-ws'],
            'created_at': '2026-11-24T00:43:51Z',
        },
        {
            'name': 'managed-ab12',
            'workspaces': ['/tmp/sbx-x', '/srv/runs/alpha/r1/n:ro'],
        },
    ]
}


class _Sbx:
    """A fake ``subprocess.run`` for one ``sbx ls --json``."""

    def __init__(
        self, stdout: str = '', returncode: int = 0,
        error: BaseException | None = None,
    ) -> None:
        self.stdout = stdout
        self.returncode = returncode
        self.error = error
        self.argv: list[str] = []

    def __call__(
        self, argv: list[str], **_kw: object
    ) -> subprocess.CompletedProcess[str]:
        self.argv = argv
        if self.error is not None:
            raise self.error
        return subprocess.CompletedProcess(
            argv, self.returncode, self.stdout, 'not signed in'
        )


def _listing(value: object) -> _Sbx:
    return _Sbx(json.dumps(value))


class TestWhatASandboxMounts(unittest.TestCase):
    def test_it_asks_sbx_for_its_json_listing(self) -> None:
        sbx = _listing(_LISTED)
        workspaces_of('managed-ab12', sbx)
        self.assertEqual(sbx.argv, ['sbx', 'ls', '--json'])

    def test_a_listed_sandbox_gives_its_folders_in_order(self) -> None:
        self.assertEqual(
            workspaces_of('managed-ab12', _listing(_LISTED)),
            ('/tmp/sbx-x', '/srv/runs/alpha/r1/n:ro'),
        )

    def test_a_sandbox_sbx_does_not_list_gives_none(self) -> None:
        self.assertIsNone(workspaces_of('managed-zz', _listing(_LISTED)))

    def test_a_sandbox_listed_without_folders_mounts_none(self) -> None:
        listed = {'sandboxes': [{'name': 'managed-ab12'}]}
        self.assertEqual(workspaces_of('managed-ab12', _listing(listed)), ())

    def test_no_sandboxes_at_all_gives_none(self) -> None:
        for listed in ({'sandboxes': None}, {'sandboxes': []}, {}):
            with self.subTest(listed=listed):
                self.assertIsNone(
                    workspaces_of('managed-ab12', _listing(listed))
                )


class TestAListingItCannotTrust(unittest.TestCase):
    def assert_refused(self, sbx: _Sbx, words: str) -> None:
        with self.assertRaises(WorkspacesError) as caught:
            workspaces_of('managed-ab12', sbx)
        self.assertIn(words, str(caught.exception))

    def test_a_failed_listing(self) -> None:
        self.assert_refused(_Sbx(returncode=1), 'not signed in')

    def test_sbx_that_cannot_run(self) -> None:
        self.assert_refused(
            _Sbx(error=FileNotFoundError('sbx')), 'cannot list sandboxes'
        )

    def test_sbx_that_hangs(self) -> None:
        self.assert_refused(
            _Sbx(error=subprocess.TimeoutExpired(['sbx'], 20)),
            'cannot list sandboxes',
        )

    def test_output_that_is_not_json(self) -> None:
        self.assert_refused(_Sbx('Error: oops'), 'cannot read')

    def test_folders_that_are_not_a_list_of_strings(self) -> None:
        for workspaces in ('/srv/runs/alpha', [1], [None]):
            with self.subTest(workspaces=workspaces):
                self.assert_refused(
                    _listing({'sandboxes': [
                        {'name': 'managed-ab12', 'workspaces': workspaces},
                    ]}),
                    'cannot read',
                )

    def test_a_sandbox_with_no_name(self) -> None:
        self.assert_refused(
            _listing({'sandboxes': [{'workspaces': ['/srv/runs/alpha']}]}),
            'cannot read',
        )

    def test_a_listing_that_is_not_an_object(self) -> None:
        self.assert_refused(_listing(['managed-ab12']), 'cannot read')


if __name__ == '__main__':
    unittest.main()
