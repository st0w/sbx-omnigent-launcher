"""A reviewer's verdict: read from its reply, its session, or asked for.

Run: python -m unittest tests.test_runner_review_verdicts
"""

from __future__ import annotations

import itertools
import threading
import unittest
from unittest import mock

from sbx_omnigent.runner.context import RunContext
from sbx_omnigent.runner.errors import PipelineRunError
from sbx_omnigent.runner.prompts.review import _VERDICT_NUDGE
from sbx_omnigent.runner.review_verdicts import ReviewVerdicts

_WHERE = 'sbx_omnigent.runner.review_verdicts'


class _VerdictTest(unittest.TestCase):
    def setUp(self) -> None:
        for target, value in (
            ('click.echo', mock.DEFAULT),
            (f'{_WHERE}.time.sleep', mock.DEFAULT),
            (f'{_WHERE}._VERDICT_POLL_DEADLINE_S', 0.0),
        ):
            patcher = mock.patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.sessions = mock.Mock()
        #: What the settled session reads, in turn; the last repeats.
        self.settled = ['']
        self.sessions.read_recent_reply_text.side_effect = self._settled
        self.driver = mock.Mock()
        self.driver.newest_item_id.return_value = 'item-1'
        ctx = RunContext(
            config=mock.Mock(), worktrees=mock.Mock(),
            sessions=self.sessions, run_id='r1', nodes={}, stage_by_id={},
            lock=threading.RLock(), max_rounds=3,
        )
        self.verdicts = ReviewVerdicts(ctx, driver=self.driver)

    def _settled(self, session: str) -> str:
        if len(self.settled) > 1:
            return self.settled.pop(0)
        return self.settled[0]


class TestTheStreamedReply(_VerdictTest):
    def test_a_verdict_in_it_is_used_as_is(self) -> None:
        reply = 'pool.rs:88 drops the guard.\n\nVERDICT: BLOCKING'
        self.assertEqual(
            self.verdicts.resolve('sess-1', reply, 'review-sec'),
            ('BLOCKING', reply),
        )
        self.sessions.wait_for_session_idle.assert_not_called()


class TestTheSettledSession(_VerdictTest):
    def test_a_verdict_that_lands_late_is_read_from_it(self) -> None:
        self.settled = ['Findings below.\n\nVERDICT: APPROVED']
        verdict, text = self.verdicts.resolve(
            'sess-1', 'Starting the review...', 'review-sec'
        )
        self.assertEqual(verdict, 'APPROVED')
        self.assertEqual(text, 'Findings below.\n\nVERDICT: APPROVED')
        self.driver.drive.assert_not_called()

    def test_it_is_polled_until_the_verdict_lands(self) -> None:
        self.settled = ['still', 'still', 'Done.\n\nVERDICT: APPROVED']
        self.driver.newest_item_id.side_effect = (
            f'item-{n}' for n in itertools.count()
        )
        with mock.patch(f'{_WHERE}._VERDICT_POLL_DEADLINE_S', 3600.0):
            verdict, _text = self.verdicts.resolve('sess-1', '', 'r')
        self.assertEqual(verdict, 'APPROVED')
        self.driver.drive.assert_not_called()


class TestANudge(_VerdictTest):
    def test_a_silent_reviewer_is_asked_once(self) -> None:
        self.settled = ['I checked the parser.']
        self.driver.drive.return_value = 'VERDICT: APPROVED'
        verdict, text = self.verdicts.resolve('sess-1', '', 'review-sec')
        self.assertEqual(verdict, 'APPROVED')
        self.assertEqual(
            self.driver.drive.call_args.args, ('sess-1', _VERDICT_NUDGE)
        )
        # Its findings were in the earlier narration; both are kept.
        self.assertEqual(text, 'I checked the parser.\n\nVERDICT: APPROVED')

    def test_a_reviewer_that_never_votes_is_the_safe_default(self) -> None:
        self.settled = ['I checked the parser.']
        self.driver.drive.return_value = 'Still checking.'
        verdict, text = self.verdicts.resolve('sess-1', '', 'review-sec')
        self.assertIsNone(verdict)
        self.assertEqual(text, 'I checked the parser.')

    def test_a_nudge_that_fails_leaves_the_safe_default(self) -> None:
        self.driver.drive.side_effect = PipelineRunError('vm gone')
        self.assertEqual(
            self.verdicts.nudge('sess-1', 'review-sec', 'notes'),
            (None, 'notes'),
        )

    def test_a_verdict_settling_after_the_nudge_counts(self) -> None:
        self.settled = ['VERDICT: BLOCKING']
        self.driver.drive.return_value = 'One moment.'
        verdict, _text = self.verdicts.nudge('sess-1', 'r', '')
        self.assertEqual(verdict, 'BLOCKING')


if __name__ == '__main__':
    unittest.main()
