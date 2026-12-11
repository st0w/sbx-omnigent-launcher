"""A single pass's pull-request title, from its plan or its task.

Run: python -m unittest tests.test_runner_render_pr_title
"""

from __future__ import annotations

import unittest

from sbx_omnigent.runner.render.pr_title import (
    TITLE_LIMIT,
    plan_title,
    run_title,
    task_title,
)

_PQ = 'Retry failed uploads with backoff'


class TestThePlansTitle(unittest.TestCase):
    def test_its_opening_heading_is_the_title(self) -> None:
        plan = f'# {_PQ}\n\n## Files to change\n- a.py\n'
        self.assertEqual(plan_title(plan), _PQ)

    def test_blank_lines_before_it_are_skipped(self) -> None:
        self.assertEqual(plan_title(f'\n  \n# {_PQ}\n'), _PQ)

    def test_a_closing_sequence_is_dropped(self) -> None:
        self.assertEqual(plan_title(f'# {_PQ} ##\n'), _PQ)

    def test_a_hash_inside_a_word_is_kept(self) -> None:
        self.assertEqual(plan_title('# Port the parser to C#\n'), (
            'Port the parser to C#'
        ))

    def test_a_plan_opening_with_prose_has_none(self) -> None:
        plan = f'Here is the plan.\n\n# {_PQ}\n'
        self.assertIsNone(plan_title(plan))

    def test_a_plan_opening_with_a_section_has_none(self) -> None:
        self.assertIsNone(plan_title('## Files to change\n- a.py\n'))

    def test_a_hash_without_a_space_is_no_heading(self) -> None:
        self.assertIsNone(plan_title(f'#{_PQ}\n'))

    def test_an_empty_heading_has_none(self) -> None:
        self.assertIsNone(plan_title('# ##\n'))

    def test_no_plan_has_none(self) -> None:
        self.assertIsNone(plan_title(None))

    def test_an_empty_plan_has_none(self) -> None:
        self.assertIsNone(plan_title(''))

    def test_its_spacing_is_collapsed(self) -> None:
        self.assertEqual(plan_title('#   two\t  words  \n'), 'two words')

    def test_invisible_characters_are_dropped(self) -> None:
        # A right-to-left override would show a reviewer a title that
        # reads differently from the text GitHub stores.
        self.assertEqual(plan_title('# safe‮ txt.exe\n'), 'safe txt.exe')

    def test_a_long_title_is_cut_to_the_limit(self) -> None:
        title = plan_title('# ' + 'word ' * 40)
        assert title is not None
        self.assertEqual(len(title), TITLE_LIMIT)

    def test_a_cut_title_says_so(self) -> None:
        title = plan_title('# ' + 'x' * 200)
        assert title is not None
        self.assertTrue(title.endswith('…'))


class TestTheTasksTitle(unittest.TestCase):
    def test_its_first_line_is_the_title(self) -> None:
        task = f'{_PQ}.\nEvery upload the client sends ...\n'
        self.assertEqual(task_title(task), f'{_PQ}.')

    def test_a_heading_gives_its_text(self) -> None:
        self.assertEqual(task_title(f'# {_PQ}\nmore\n'), _PQ)

    def test_blank_lines_before_it_are_skipped(self) -> None:
        self.assertEqual(task_title(f'\n\n  {_PQ}\n'), _PQ)

    def test_no_task_has_none(self) -> None:
        self.assertIsNone(task_title(None))

    def test_a_blank_task_has_none(self) -> None:
        self.assertIsNone(task_title(' \n\t\n'))

    def test_a_long_line_is_cut_to_the_limit(self) -> None:
        title = task_title('y' * 300)
        assert title is not None
        self.assertEqual(len(title), TITLE_LIMIT)


class TestTheRunsTitle(unittest.TestCase):
    def test_the_plans_title_comes_first(self) -> None:
        self.assertEqual(
            run_title('uploads', plan=f'# {_PQ}\n', task='the brief'),
            f'[pipeline] uploads: {_PQ}',
        )

    def test_without_one_the_tasks_first_line(self) -> None:
        self.assertEqual(
            run_title('uploads', plan='The plan.\n', task='the brief\n'),
            '[pipeline] uploads: the brief',
        )

    def test_without_either_only_the_name(self) -> None:
        self.assertEqual(
            run_title('uploads', plan=None, task=None),
            '[pipeline] uploads',
        )

    def test_a_blank_task_gives_only_the_name(self) -> None:
        self.assertEqual(
            run_title('uploads', plan='', task='  \n'),
            '[pipeline] uploads',
        )


if __name__ == '__main__':
    unittest.main()
