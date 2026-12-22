"""The hosts one harness's VM may reach beyond the shared allowlist.

Run: python -m unittest tests.test_harness_egress
"""

from __future__ import annotations

import unittest

from sbx_omnigent import codex, google_hosts
from sbx_omnigent.agy_install import PIN_EGRESS
from sbx_omnigent.harness_egress import harness_egress


def _hosts(
    credential: str | None, *, location: str | None = 'us',
    update: bool = False, pinned: bool = False,
) -> tuple[str, ...]:
    return harness_egress(
        credential, agy_location=location, agy_update=update,
        agy_pinned=pinned,
    )


class TestAnAgyVm(unittest.TestCase):
    def test_it_reaches_the_model_apis_its_token_covers(self) -> None:
        hosts = _hosts('agy')
        self.assertIn('aiplatform.googleapis.com', hosts)
        self.assertIn('www.googleapis.com', hosts)
        self.assertEqual(hosts, google_hosts.SWAP_HOSTS)

    def test_no_wildcard_and_no_other_google_service(self) -> None:
        hosts = _hosts('agy', update=True)
        self.assertFalse([h for h in hosts if '*' in h])
        for other in ('iam.googleapis.com', 'secretmanager.googleapis.com'):
            with self.subTest(host=other):
                self.assertNotIn(other, hosts)

    def test_a_regional_location_adds_its_vertex_host(self) -> None:
        self.assertIn(
            'us-central1-aiplatform.googleapis.com',
            _hosts('agy', location='us-central1'),
        )

    def test_updating_adds_the_updater_hosts(self) -> None:
        self.assertEqual(
            _hosts('agy', update=True),
            (*google_hosts.SWAP_HOSTS, *google_hosts.UPDATE_EGRESS),
        )

    def test_a_pinned_update_reaches_the_release_not_the_updater(
        self,
    ) -> None:
        self.assertEqual(
            _hosts('agy', update=True, pinned=True),
            (*google_hosts.SWAP_HOSTS, *PIN_EGRESS),
        )

    def test_a_pin_without_updating_adds_nothing(self) -> None:
        self.assertEqual(
            _hosts('agy', pinned=True), google_hosts.SWAP_HOSTS
        )

    def test_a_location_that_is_not_one_is_refused(self) -> None:
        for location in ('US', 'us_central1', 'evil.com/x', ''):
            with self.subTest(location=location), \
                    self.assertRaises(ValueError):
                _hosts('agy', location=location)


class TestTheOtherHarnesses(unittest.TestCase):
    def test_a_codex_vm_gets_only_its_auth_hosts(self) -> None:
        self.assertEqual(_hosts('codex', update=True), codex.CODEX_EGRESS)

    def test_a_claude_vm_gets_nothing_extra(self) -> None:
        self.assertEqual(_hosts(None, update=True), ())

    def test_an_unknown_credential_gets_nothing(self) -> None:
        self.assertEqual(_hosts('other'), ())


if __name__ == '__main__':
    unittest.main()
