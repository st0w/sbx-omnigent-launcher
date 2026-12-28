"""The approved plan's ``Pull request text`` in a pull request body.

Run: python -m unittest tests.test_runner_render_pr_text
"""

from __future__ import annotations

import unittest

from sbx_omnigent.runner.render.pr_body import render_pr_body
from sbx_omnigent.runner.render.pr_text import (
    PR_TEXT_CHARS,
    PR_TEXT_HEADING,
)

_TEXT = '- The existing test `bounds_test` changes: it pinned the limit.'


def _body(pr_text: str | None = None, *, omit: bool = False) -> str:
    """:returns: A body with *pr_text*, or one never given it."""
    if omit:
        return render_pr_body(
            summary='**[k1]** Keys, closes #135',
            series_note='Builds on #593.',
            plan_doc='docs/plans/demo-k1.md',
        )
    return render_pr_body(
        summary='**[k1]** Keys, closes #135',
        series_note='Builds on #593.',
        plan_doc='docs/plans/demo-k1.md',
        pr_text=pr_text,
    )


class TestTheSection(unittest.TestCase):
    def test_it_is_copied_word_for_word(self) -> None:
        self.assertIn(_TEXT, _body(pr_text=_TEXT))

    def test_it_follows_the_summary_and_series_note(self) -> None:
        body = _body(pr_text=_TEXT)
        self.assertLess(body.index('Builds on #593.'),
                        body.index(PR_TEXT_HEADING))
        self.assertLess(body.index(_TEXT),
                        body.index('Built by an automated pipeline'))

    def test_it_names_the_plan_and_what_was_changed(self) -> None:
        body = _body(pr_text=_TEXT)
        note = body[body.index(PR_TEXT_HEADING):body.index(_TEXT)]
        self.assertIn('`docs/plans/demo-k1.md`', note)
        self.assertIn('closes', note)

    def test_without_it_the_body_is_unchanged(self) -> None:
        self.assertEqual(_body(pr_text=None), _body(omit=True))
        self.assertNotIn(PR_TEXT_HEADING, _body(omit=True))


class TestItClosesNothing(unittest.TestCase):
    def test_its_closing_keywords_are_code(self) -> None:
        body = _body(pr_text='This fixes #10.')
        self.assertIn('This `fixes #10`.', body)

    def test_the_summarys_own_keyword_stays_live(self) -> None:
        body = _body(pr_text='This fixes #10.')
        self.assertIn('**[k1]** Keys, closes #135', body)


class TestALongSection(unittest.TestCase):
    def test_it_is_cut_with_a_pointer_to_the_plan(self) -> None:
        text = '\n'.join(f'- line {n:05d}' for n in range(2000))
        body = _body(pr_text=text)
        section = body[body.index(PR_TEXT_HEADING):
                       body.index('Built by an automated pipeline')]
        self.assertLess(len(section), PR_TEXT_CHARS + 600)
        self.assertIn('the whole section is in `docs/plans/demo-k1.md`',
                      section)
        self.assertNotIn('line 01999', section)

    def test_a_fence_open_at_the_cut_is_closed(self) -> None:
        text = '````\n' + '\n'.join('x' * 70 for _ in range(200))
        body = _body(pr_text=text)
        section = body[body.index(PR_TEXT_HEADING):
                       body.index('Built by an automated pipeline')]
        self.assertEqual(section.count('````'), 2)

    def test_a_short_section_is_not_cut(self) -> None:
        self.assertNotIn('the whole section is in', _body(pr_text=_TEXT))


if __name__ == '__main__':
    unittest.main()
