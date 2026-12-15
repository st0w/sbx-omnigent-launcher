"""The Google hosts an agy VM reaches, and which get the token."""

from __future__ import annotations

import unittest

from sbx_omnigent.google_hosts import SWAP_HOSTS, swap_hosts_for


class TestTheSwapHosts(unittest.TestCase):
    def test_the_hosts_are_exact_never_a_wildcard(self) -> None:
        # The secret puts its placeholder in EVERY sandbox's
        # environment, so a wildcard target handed the real Google
        # token to any process in any sandbox, on any googleapis API:
        # Storage, IAM, Secret Manager (#130).
        for host in SWAP_HOSTS:
            with self.subTest(host=host):
                self.assertNotRegex(host, r'[*?\[\]]')
                self.assertTrue(host.endswith('.googleapis.com'))

    def test_the_hosts_are_the_ones_agy_authenticates_to(self) -> None:
        self.assertEqual(SWAP_HOSTS, (
            'aiplatform.googleapis.com',
            'aiplatform.us.rep.googleapis.com',
            'aiplatform.eu.rep.googleapis.com',
            'businessaicode.googleapis.com',
            'businessaicode.us.rep.googleapis.com',
            'businessaicode.eu.rep.googleapis.com',
            'cloudcode-pa.googleapis.com',
            'www.googleapis.com',
        ))

    def test_no_sensitive_google_api_is_a_target(self) -> None:
        for api in ('storage', 'iam', 'secretmanager', 'cloudkms',
                    'compute', 'iamcredentials', 'sts', 'oauth2'):
            with self.subTest(api=api):
                self.assertNotIn(f'{api}.googleapis.com', SWAP_HOSTS)


class TestSwapHostsFollowTheLocation(unittest.TestCase):
    """Each agy VM's secret covers the Vertex AI host its configured
    location calls, so a regional location needs no harvester flag."""

    def test_multi_region_and_global_need_nothing_extra(self) -> None:
        for location in ('us', 'eu', 'global', None):
            with self.subTest(location=location):
                self.assertEqual(swap_hosts_for(location), SWAP_HOSTS)

    def test_a_regional_location_adds_its_endpoint(self) -> None:
        self.assertEqual(
            swap_hosts_for('us-central1'),
            (*SWAP_HOSTS, 'us-central1-aiplatform.googleapis.com'),
        )

    def test_a_location_that_is_not_one_is_refused(self) -> None:
        for location in ('', 'US', 'us central1', '../x', 'x.evil.com',
                         'us-central1;rm'):
            with self.subTest(location=location):
                with self.assertRaises(ValueError):
                    swap_hosts_for(location)


if __name__ == '__main__':
    unittest.main()
