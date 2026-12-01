"""Exact edits to a plan: how they are read, and applied or refused.

Run: python -m unittest tests.test_runner_plan_edits
"""

from __future__ import annotations

import unittest

from sbx_omnigent.runner.plan_approval.edits import (
    EditsRefused,
    PlanEdit,
    apply_edits,
    parse_edits,
)

_PLAN = (
    '# Plan\n\nintro\n\n'
    '## 1. Ports\nports are u16\n\n'
    '## 2. Storage\nTABLE ports\n\n'
    '### 2.1 Indexes\none index\n\n'
    '```sh\n# not a heading\n```\n\n'
    '## 3. Tests\ncover ranges\n'
)


def _find(old: str, new: str) -> PlanEdit:
    return PlanEdit('FIND', old, new)


def _section(heading: str, new: str) -> PlanEdit:
    return PlanEdit('SECTION', heading, new)


class TestReadingEdits(unittest.TestCase):
    def test_a_find_edit(self) -> None:
        self.assertEqual(
            parse_edits(
                'Agreed:\n<<<<<<< FIND\nTABLE ports\n=======\n'
                'TABLE port_ranges\n>>>>>>> REPLACE\nApprove?'
            ),
            [_find('TABLE ports', 'TABLE port_ranges')],
        )

    def test_a_section_edit(self) -> None:
        self.assertEqual(
            parse_edits(
                '<<<<<<< SECTION\n## 3. Tests\n=======\n## 3. Tests\nall\n'
                '>>>>>>> REPLACE'
            ),
            [_section('## 3. Tests', '## 3. Tests\nall')],
        )

    def test_several_in_order_and_their_fences_left_out(self) -> None:
        edits = parse_edits(
            '~~~~\n<<<<<<< FIND\na\n=======\nb\n>>>>>>> REPLACE\n~~~~\n'
            'and\n~~~~\n<<<<<<< FIND\nc\n=======\n\n>>>>>>> REPLACE\n~~~~'
        )
        self.assertEqual(edits, [_find('a', 'b'), _find('c', '')])

    def test_a_message_with_none_has_none(self) -> None:
        for text in (None, '', 'I will rename the table. Approve?'):
            with self.subTest(text=text):
                self.assertEqual(parse_edits(text), [])

    def test_an_edit_with_no_split_is_refused(self) -> None:
        with self.assertRaises(EditsRefused) as caught:
            parse_edits('<<<<<<< FIND\na\n>>>>>>> REPLACE')
        self.assertIn('edit 1 (FIND) has no "=======" line',
                      caught.exception.reasons[0])

    def test_an_edit_that_never_ends_is_refused(self) -> None:
        with self.assertRaises(EditsRefused) as caught:
            parse_edits('<<<<<<< SECTION\n## 3. Tests\n=======\nnew')
        self.assertIn('never ends', caught.exception.reasons[0])


class TestAFindEdit(unittest.TestCase):
    def test_replaces_the_passage_and_nothing_else(self) -> None:
        out = apply_edits(_PLAN, [_find('TABLE ports', 'TABLE port_ranges')])
        self.assertEqual(
            out, _PLAN.replace('TABLE ports', 'TABLE port_ranges')
        )

    def test_an_empty_replacement_deletes(self) -> None:
        out = apply_edits(_PLAN, [_find('ports are u16\n', '')])
        self.assertNotIn('ports are u16', out)

    def test_a_passage_not_in_the_plan_is_refused(self) -> None:
        with self.assertRaises(EditsRefused) as caught:
            apply_edits(
                _PLAN, [_find('TABLE port', 'x'), _find('TABLE  ports', 'y')]
            )
        self.assertEqual(len(caught.exception.reasons), 1)
        self.assertIn('edit 2 (FIND): the passage is not in the plan',
                      caught.exception.reasons[0])

    def test_a_passage_found_twice_is_refused(self) -> None:
        with self.assertRaises(EditsRefused) as caught:
            apply_edits(_PLAN, [_find('ports', 'x')])
        self.assertIn('occurs 2 times', caught.exception.reasons[0])

    def test_an_empty_passage_is_refused(self) -> None:
        with self.assertRaises(EditsRefused):
            apply_edits(_PLAN, [_find('\n', 'x')])


class TestASectionEdit(unittest.TestCase):
    def test_runs_to_the_next_heading_of_its_level(self) -> None:
        out = apply_edits(
            _PLAN, [_section('## 2. Storage', '## 2. Storage\nTABLE ranges')]
        )
        self.assertEqual(
            out,
            '# Plan\n\nintro\n\n## 1. Ports\nports are u16\n\n'
            '## 2. Storage\nTABLE ranges\n\n## 3. Tests\ncover ranges\n',
        )

    def test_a_heading_inside_a_code_block_is_not_one(self) -> None:
        out = apply_edits(
            _PLAN, [_section('### 2.1 Indexes', '### 2.1 Indexes\ntwo')]
        )
        self.assertIn('### 2.1 Indexes\ntwo\n\n## 3. Tests', out)

    def test_the_last_section_runs_to_the_end(self) -> None:
        out = apply_edits(_PLAN, [_section('## 3. Tests', '## 3. Tests\nall')])
        self.assertTrue(out.endswith('## 3. Tests\nall\n'))

    def test_a_heading_not_in_the_plan_is_refused(self) -> None:
        with self.assertRaises(EditsRefused) as caught:
            apply_edits(_PLAN, [_section('## 4. Docs', 'x')])
        self.assertIn('the heading is not in the plan',
                      caught.exception.reasons[0])

    def test_a_line_that_is_no_heading_is_refused(self) -> None:
        with self.assertRaises(EditsRefused) as caught:
            apply_edits(_PLAN, [_section('Storage', 'x')])
        self.assertIn('must name one markdown heading line',
                      caught.exception.reasons[0])


class TestSeveralEdits(unittest.TestCase):
    def test_all_apply_whatever_their_order(self) -> None:
        edits = [_find('cover ranges', 'cover all'), _find('intro', 'INTRO')]
        out = apply_edits(_PLAN, edits)
        self.assertEqual(out, apply_edits(_PLAN, edits[::-1]))
        self.assertIn('INTRO', out)
        self.assertIn('cover all', out)

    def test_none_applies_when_one_is_refused(self) -> None:
        with self.assertRaises(EditsRefused):
            apply_edits(_PLAN, [_find('intro', 'INTRO'), _find('nope', 'x')])

    def test_one_never_matches_text_another_wrote(self) -> None:
        # Each is located in the plan as it stands, before any applies.
        with self.assertRaises(EditsRefused):
            apply_edits(_PLAN, [_find('intro', 'NEW'), _find('NEW', 'x')])

    def test_two_that_change_the_same_text_are_refused(self) -> None:
        with self.assertRaises(EditsRefused) as caught:
            apply_edits(_PLAN, [
                _find('TABLE ports', 'x'),
                _section('## 2. Storage', '## 2. Storage'),
            ])
        self.assertIn('change the same text', caught.exception.reasons[0])


if __name__ == '__main__':
    unittest.main()
