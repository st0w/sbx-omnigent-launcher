"""The approved plan's ``Pull request text`` section, found.

A brief can require a pull request to state things, and the planner
writes them under that heading. Two campaign PRs said none of what
their plans required, because nothing read the section.

Run: python -m unittest tests.test_runner_parsing_pr_text
"""

from __future__ import annotations

import unittest

from sbx_omnigent.pipeline.model import Subtask
from sbx_omnigent.runner.parsing.pr_text import pr_text_section
from sbx_omnigent.runner.prompts.plans import plan_ending

_PLAN = """\
# Rotate keys

## 1. Files

- keys.rs changes.

## Pull request text

- The existing test `bounds_test` changes: it pinned the old limit.
- The live run must confirm a 1970 `created_at` is read as unset.

### Detail

Still part of the section.

## 3. Build order

- Not part of the section.
"""


class TestTheSection(unittest.TestCase):
    def test_it_is_copied_to_the_next_heading_of_its_level(self) -> None:
        text = pr_text_section(_PLAN)
        assert text is not None
        self.assertTrue(text.startswith('- The existing test `bounds_test`'))
        self.assertIn('### Detail\n\nStill part of the section.', text)
        self.assertNotIn('Build order', text)

    def test_its_text_is_kept_word_for_word(self) -> None:
        self.assertIn(
            '- The live run must confirm a 1970 `created_at` is read as '
            'unset.',
            pr_text_section(_PLAN) or '',
        )

    def test_a_higher_heading_ends_it(self) -> None:
        plan = '## Pull request text\n\nsay this\n\n# Appendix\n\nnot this\n'
        self.assertEqual(pr_text_section(plan), 'say this')

    def test_the_last_section_runs_to_the_end(self) -> None:
        plan = '# T\n\n## Pull request text\n\nsay this\n'
        self.assertEqual(pr_text_section(plan), 'say this')


class TestTheHeading(unittest.TestCase):
    def text(self, heading: str) -> str | None:
        return pr_text_section(f'# T\n\n{heading}\n\nsay this\n')

    def test_any_level_and_any_case(self) -> None:
        for heading in ('# pull request text', '### PULL REQUEST TEXT',
                        '## Pull Request Text ##'):
            with self.subTest(heading=heading):
                self.assertEqual(self.text(heading), 'say this')

    def test_a_section_number_may_lead_it(self) -> None:
        for heading in ('## 12. Pull request text', '## 12) Pull request text',
                        '## 4.2. Pull request text'):
            with self.subTest(heading=heading):
                self.assertEqual(self.text(heading), 'say this')

    def test_anything_else_is_not_the_section(self) -> None:
        for heading in ('## Pull request text for later',
                        '## About the pull request text',
                        '## 12 Pull request text',
                        '## Pull request', 'Pull request text'):
            with self.subTest(heading=heading):
                self.assertIsNone(self.text(heading))


class TestCodeFences(unittest.TestCase):
    def test_a_heading_inside_a_fence_is_not_the_section(self) -> None:
        plan = '# T\n\n```\n## Pull request text\nnot this\n```\n'
        self.assertIsNone(pr_text_section(plan))

    def test_a_hash_line_inside_a_fence_does_not_end_it(self) -> None:
        plan = (
            '## Pull request text\n\nsay this\n\n~~~~\n# a comment\n~~~~\n\n'
            'and this\n\n## Next\n'
        )
        text = pr_text_section(plan) or ''
        self.assertIn('# a comment', text)
        self.assertTrue(text.endswith('and this'))


class TestAModulesSubsection(unittest.TestCase):
    _PLAN = """\
## 9. Pull request text

Shared by both.

### `[k8s-paging]`

- No existing test was changed.

### `[k8s-token]`, second

- The token test changes: it pinned the old expiry.

## 10. Checks
"""

    def test_only_the_modules_own_subsection_is_copied(self) -> None:
        self.assertEqual(
            pr_text_section(self._PLAN, 'k8s-paging'),
            '- No existing test was changed.',
        )

    def test_trailing_text_on_its_heading_is_fine(self) -> None:
        self.assertEqual(
            pr_text_section(self._PLAN, 'k8s-token'),
            '- The token test changes: it pinned the old expiry.',
        )

    def test_its_id_need_not_be_in_backticks(self) -> None:
        plan = '## Pull request text\n\n### [m1] storage\n\nsay this\n'
        self.assertEqual(pr_text_section(plan, 'm1'), 'say this')

    def test_without_its_own_the_whole_section_is_copied(self) -> None:
        text = pr_text_section(self._PLAN, 'k8s-other') or ''
        self.assertTrue(text.startswith('Shared by both.'))
        self.assertIn('[k8s-token]', text)

    def test_outside_a_module_the_whole_section_is_copied(self) -> None:
        text = pr_text_section(self._PLAN) or ''
        self.assertIn('[k8s-paging]', text)

    def test_a_subsection_elsewhere_in_the_plan_is_not_its(self) -> None:
        plan = (
            '## Build order\n\n### `[m1]`\n\nbuild it\n\n'
            '## Pull request text\n\nsay this\n'
        )
        self.assertEqual(pr_text_section(plan, 'm1'), 'say this')


class TestTheLaunchersOwnBlocks(unittest.TestCase):
    """The blocks a plan ends with are plain lines, not headings."""

    def test_a_subtasks_block_ends_it(self) -> None:
        plan = (
            '## Pull request text\n\nsay this\n\nSUBTASKS:\n'
            '- [core] contracts\nSURFACE: none\n'
        )
        self.assertEqual(pr_text_section(plan), 'say this')

    def test_a_decisions_block_ends_it(self) -> None:
        for marker in ('DECISIONS FOR LATER MODULES:',
                       '**DECISIONS FOR LATER MODULES:**'):
            with self.subTest(marker=marker):
                plan = (
                    f'## Pull request text\n\nsay this\n\n{marker}\n'
                    '- keys are rotated daily\n'
                )
                self.assertEqual(pr_text_section(plan), 'say this')


class TestThePlannerIsAskedForIt(unittest.TestCase):
    """The ask goes with the plan's first turn and any rewrite."""

    def test_both_planners_are_asked_for_the_section(self) -> None:
        module = Subtask(id='m1', title='storage')
        for ending in (plan_ending(None), plan_ending(module)):
            with self.subTest(ending=ending[:40]):
                self.assertIn('"Pull request text"', ending)
                self.assertIn('which existing tests change', ending)

    def test_it_asks_for_facts_not_the_rule(self) -> None:
        self.assertIn('Do not restate the brief', plan_ending(None))

    def test_a_flat_plan_gives_each_increment_its_own(self) -> None:
        self.assertIn('"[core]"', plan_ending(None))

    def test_it_comes_before_the_blocks_the_plan_ends_with(self) -> None:
        flat = plan_ending(None)
        self.assertLess(flat.index('Pull request text'),
                        flat.index('SUBTASKS:'))
        mod = plan_ending(Subtask(id='m1', title='storage'))
        self.assertLess(mod.index('Pull request text'),
                        mod.index('DECISIONS FOR LATER MODULES'))


class TestNothingToCopy(unittest.TestCase):
    def test_no_plan(self) -> None:
        for plan in (None, ''):
            with self.subTest(plan=plan):
                self.assertIsNone(pr_text_section(plan))

    def test_no_section(self) -> None:
        self.assertIsNone(pr_text_section('# T\n\n## Files\n\nkeys.rs\n'))

    def test_an_empty_section(self) -> None:
        self.assertIsNone(
            pr_text_section('## Pull request text\n\n\n## Next\n\nx\n')
        )


if __name__ == '__main__':
    unittest.main()
