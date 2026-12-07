"""Tests for reading pending prompts and choosing each one's answer."""

from __future__ import annotations

import unittest

from sbx_omnigent import elicitations
from sbx_omnigent.elicitations import ASK_IN_TEXT, Verdict, text, verdicts


def _question(elicitation_id: str = 'el_q') -> dict[str, object]:
    """
    A Claude AskUserQuestion prompt, shaped as Omnigent 0.23.0 sends it.

    :param elicitation_id: The prompt's correlation id.
    :returns: The pending entry.
    """
    return {
        'type': 'response.elicitation_request',
        'elicitation_id': elicitation_id,
        'params': {
            'message': 'Claude wants to call **AskUserQuestion**',
            'tool_name': 'AskUserQuestion',
            'ask_user_question': {
                'questions': [{
                    'question': 'Which format?',
                    'options': [{'label': 'A'}, {'label': 'B'}],
                    'multiSelect': False,
                }],
            },
        },
    }


def _permission(elicitation_id: str, tool: str = 'Bash') -> dict[str, object]:
    """
    A Claude permission prompt for an ordinary tool.

    :param elicitation_id: The prompt's correlation id.
    :param tool: The gated tool.
    :returns: The pending entry.
    """
    return {
        'type': 'response.elicitation_request',
        'elicitation_id': elicitation_id,
        'params': {
            'message': f'Claude wants to call **{tool}**',
            'tool_name': tool,
        },
    }


_DECLINE = Verdict('el_q', 'decline', {'feedback': ASK_IN_TEXT})


class TestPendingText(unittest.TestCase):
    """The payload shape is the server's, not ours — losing the
    question to a parse miss would leave a human with a bare timeout."""

    def test_common_shapes(self) -> None:
        for key in ('message', 'question', 'prompt', 'text', 'title'):
            with self.subTest(key=key):
                self.assertEqual(text([{key: 'pick one'}]), 'pick one')

    def test_an_unknown_shape_still_surfaces_something(self) -> None:
        self.assertIn('weird', text([{'weird': 'shape'}]))

    def test_a_bare_string_survives(self) -> None:
        self.assertEqual(text(['just text']), 'just text')

    def test_nothing_pending_is_empty(self) -> None:
        for empty in ([], None, 'nonsense', 0):
            with self.subTest(empty=empty):
                self.assertEqual(text(empty), '')

    def test_it_is_bounded(self) -> None:
        self.assertLessEqual(len(text([{'message': 'x' * 5000}])), 600)


class TestAPermissionIsAccepted(unittest.TestCase):
    """The microVM is the containment boundary, so a permission
    prompt inside one is latency, not a safety decision."""

    def test_an_ordinary_tool_is_accepted(self) -> None:
        self.assertEqual(
            verdicts([_permission('el_a')]), (Verdict('el_a', 'accept'),)
        )

    def test_an_accept_sends_no_content(self) -> None:
        (verdict,) = verdicts([_permission('el_a')])
        self.assertIsNone(verdict.content)

    def test_an_entry_without_params_is_accepted(self) -> None:
        self.assertEqual(
            verdicts([{'elicitation_id': 'el_a'}]),
            (Verdict('el_a', 'accept'),),
        )

    def test_params_of_the_wrong_type_are_accepted(self) -> None:
        for params in ('AskUserQuestion', ['AskUserQuestion'], 42, None):
            with self.subTest(params=params):
                entry = {'elicitation_id': 'el_a', 'params': params}
                self.assertEqual(
                    verdicts([entry]), (Verdict('el_a', 'accept'),)
                )

    def test_a_tool_name_of_the_wrong_type_is_accepted(self) -> None:
        for name in (42, None, ['AskUserQuestion'], {'n': 'x'}):
            with self.subTest(name=name):
                entry = {
                    'elicitation_id': 'el_a',
                    'params': {'tool_name': name},
                }
                self.assertEqual(
                    verdicts([entry]), (Verdict('el_a', 'accept'),)
                )

    def test_a_similar_tool_name_is_not_a_question(self) -> None:
        for name in ('askuserquestion', 'AskUserQuestion ', 'ExitPlanMode'):
            with self.subTest(name=name):
                (verdict,) = verdicts([_permission('el_a', name)])
                self.assertEqual(verdict.action, 'accept')


class TestAQuestionIsDeclined(unittest.TestCase):
    """
    A bare yes to Claude's AskUserQuestion carries no answers, so
    Claude Code opens its own picker in the VM's terminal, where nobody
    can see it, and the turn hangs. Declined with a note, the agent
    asks again in a normal message that a human answers.
    """

    def test_a_question_is_declined_with_the_note(self) -> None:
        self.assertEqual(verdicts([_question()]), (_DECLINE,))

    def test_the_note_tells_the_agent_to_ask_in_a_message(self) -> None:
        self.assertIn('normal message', ASK_IN_TEXT)

    def test_each_entry_gets_its_own_answer(self) -> None:
        pending = [_permission('el_a'), _question(), _permission('el_b')]
        self.assertEqual(
            verdicts(pending),
            (
                Verdict('el_a', 'accept'),
                _DECLINE,
                Verdict('el_b', 'accept'),
            ),
        )

    def test_every_answer_is_one_the_server_accepts(self) -> None:
        pending = [_permission('el_a'), _question()]
        for verdict in verdicts(pending):
            with self.subTest(verdict=verdict):
                self.assertIn(verdict.action, elicitations.ACTIONS)


class TestReadingPendingIds(unittest.TestCase):
    """
    The ids are what makes a prompt answerable; the text only makes it
    reportable. Read defensively — the payload shape is the server's.
    """

    def test_entries_without_a_usable_id_are_skipped(self) -> None:
        # One good entry among junk must still be answerable: dropping
        # the whole batch would strand a turn that could have continued.
        pending = [
            'not a dict',
            {'params': {'message': 'no id here'}},
            {'elicitation_id': ''},
            {'elicitation_id': 42},
            {'elicitation_id': 'elicit_ok'},
        ]
        self.assertEqual(
            [v.elicitation_id for v in verdicts(pending)], ['elicit_ok']
        )

    def test_a_non_list_payload_yields_nothing(self) -> None:
        for value in (None, {}, '', 0, {'elicitation_id': 'x'}):
            with self.subTest(value=value):
                self.assertEqual(verdicts(value), ())

    def test_the_same_id_is_never_answered_twice(self) -> None:
        pending = [_question('dup'), _question('dup')]
        self.assertEqual(len(verdicts(pending)), 1)


if __name__ == '__main__':
    unittest.main()
