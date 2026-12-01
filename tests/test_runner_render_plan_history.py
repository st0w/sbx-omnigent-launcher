"""The record of a plan's versions committed beside the plan.

Run: python -m unittest tests.test_runner_render_plan_history
"""

from __future__ import annotations

import hashlib
import unittest

from sbx_omnigent.runner.plan_approval.versions import PlanVersion
from sbx_omnigent.runner.render.plan_history import render_plan_history
from tests.support.records import plan_version

_V1 = plan_version(1, '# Plan\nTABLE ports\n', 'approved')
_V2 = plan_version(2, '# Plan\nTABLE port_ranges\n', 'edited')


def _render(*versions: PlanVersion) -> str:
    return render_plan_history(
        versions, title='Plan versions', plan_doc='docs/plans/mods.md'
    )


class TestTheRecord(unittest.TestCase):
    def test_no_versions_is_no_record(self) -> None:
        self.assertEqual(_render(), '')

    def test_it_links_the_plan_it_ends_with(self) -> None:
        self.assertIn('[mods.md](mods.md)', _render(_V1))

    def test_each_version_is_listed_with_how_and_its_digest(self) -> None:
        doc = _render(_V1, _V2)
        digest = hashlib.sha256(_V2.text.strip().encode()).hexdigest()
        self.assertIn(
            f'| 2 | approved edits, applied exactly | 25 | `{digest}` |', doc
        )
        self.assertIn('| 1 | approved as written |', doc)

    def test_each_change_is_a_diff_from_the_version_before(self) -> None:
        doc = _render(_V1, _V2)
        self.assertIn('## Version 1 to 2', doc)
        self.assertIn('-TABLE ports\n+TABLE port_ranges', doc)

    def test_no_version_is_copied_out_whole(self) -> None:
        # The plan committed beside it is the last version.
        self.assertNotIn('TABLE ports', _render(_V1))

    def test_a_diff_of_code_blocks_keeps_its_own_fence(self) -> None:
        v1 = plan_version(1, '```sql\nSELECT 1\n```\n', 'approved')
        v2 = plan_version(2, '````sh\nls\n````\n', 'edited')
        doc = _render(v1, v2)
        self.assertIn('`````diff', doc)
        self.assertTrue(doc.rstrip().endswith('`````'))


if __name__ == '__main__':
    unittest.main()
