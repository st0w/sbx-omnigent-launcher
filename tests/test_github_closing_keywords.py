"""Closing keywords in planner text sent to GitHub close nothing.

A pull request that says ``fixes #12`` closes issue 12 when it merges.
The approved plan's ``Pull request text`` is planner-written and copied
into the body, so its keywords are put in code spans, where GitHub
reads no reference. The summary line's own keyword is left live: it is
how a module's PR closes its issue.

Run: python -m unittest tests.test_github_closing_keywords
"""

from __future__ import annotations

import unittest

from sbx_omnigent.github_mentions import neutralize_closing_keywords


class TestClosingKeywords(unittest.TestCase):
    def test_each_keyword_and_reference_form(self) -> None:
        cases = {
            'this fixes #12.': 'this `fixes #12`.',
            'Closes: #3': '`Closes: #3`',
            'resolved owner/repo#4': '`resolved owner/repo#4`',
            'close https://github.com/o/r/issues/5 too':
                '`close https://github.com/o/r/issues/5` too',
            'Fixed #1 and resolves #2':
                '`Fixed #1` and `resolves #2`',
        }
        for text, want in cases.items():
            with self.subTest(text=text):
                self.assertEqual(neutralize_closing_keywords(text), want)

    def test_other_words_and_bare_references_are_left(self) -> None:
        for text in ('enclose #1', 'prefixes #2', 'see #3',
                     'fixes the bug', 'closes #'):
            with self.subTest(text=text):
                self.assertEqual(neutralize_closing_keywords(text), text)

    def test_code_is_left_alone(self) -> None:
        text = 'run `fixes #1` here\n\n```\nfixes #2\n```\n'
        self.assertEqual(neutralize_closing_keywords(text), text)

    def test_running_it_twice_changes_nothing(self) -> None:
        once = neutralize_closing_keywords('fixes #12')
        self.assertEqual(neutralize_closing_keywords(once), once)


if __name__ == '__main__':
    unittest.main()
