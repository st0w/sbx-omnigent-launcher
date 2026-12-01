"""What a run records about judgments and reviews.

Run: python -m unittest tests.test_runner_records
"""

from __future__ import annotations

import unittest

from sbx_omnigent.runner.records.judging import JudgePick
from sbx_omnigent.runner.records.reviews import ReviewRecord
from tests.support.records import restored


class TestJudgePickRecordsTheField(unittest.TestCase):
    def _pick(self, **kw):
        base = {
            'chunk': None, 'stage': 'pick', 'candidates': ('impl-b',),
            'selected': 'impl-b', 'stated': None,
        }
        return JudgePick(**{**base, **kw})

    def test_forfeits_and_uncontested_survive_a_round_trip(self) -> None:
        pick = self._pick(
            forfeited=(('impl-a', 'review-a', 3),), uncontested=True
        )
        self.assertEqual(
            restored(JudgePick, pick.model_dump(mode='json')), pick
        )

    def test_a_pick_from_older_state_is_contested_with_no_forfeits(
        self,
    ) -> None:
        raw = self._pick(stated='impl-b').model_dump(mode='json')
        del raw['forfeited'], raw['uncontested']
        pick = restored(JudgePick, raw)
        self.assertEqual(pick.forfeited, ())
        self.assertFalse(pick.uncontested)

    def test_a_malformed_forfeit_is_dropped(self) -> None:
        raw = self._pick().model_dump(mode='json')
        raw['forfeited'] = [['impl-a', 'review-a', 'three'], 'junk',
                            ['impl-c', 'review-c', 2]]
        pick = restored(JudgePick, raw)
        self.assertEqual(pick.forfeited, (('impl-c', 'review-c', 2),))


class TestTheCandidatesThatDoNotShip(unittest.TestCase):
    def test_a_judged_pick_names_the_one_not_selected(self) -> None:
        pick = JudgePick(
            chunk='m1', stage='pick', candidates=('impl-a', 'impl-b'),
            selected='impl-a', stated='impl-a',
        )
        self.assertEqual(pick.losers, {'impl-b'})

    def test_a_withdrawn_candidate_is_one(self) -> None:
        # A withdrawn candidate is not among those judged.
        pick = JudgePick(
            chunk='m1', stage='pick', candidates=('impl-b',),
            selected='impl-b', stated=None,
            forfeited=(('impl-a', 'review-a', 3),), uncontested=True,
        )
        self.assertEqual(pick.losers, {'impl-a'})

    def test_the_winner_never_is(self) -> None:
        pick = JudgePick(
            chunk='m1', stage='pick', candidates=('impl-a', 'impl-a'),
            selected='impl-a', stated='impl-a',
        )
        self.assertEqual(pick.losers, frozenset())


class TestReviewRecordCarriesTheSections(unittest.TestCase):
    """
    The sections survive a resume, and their absence is not a failure.

    State written before the split has no section keys. It must restore
    as "uncategorized" rather than refusing to load — that is the whole
    reason RUN_STATE_VERSION does not move for this change, and a run
    was in flight when it landed.
    """

    def test_the_sections_round_trip_through_state(self) -> None:
        rec = ReviewRecord(
            chunk='m1', stage='review-a', reviewer='sec', round_no=1,
            verdict='APPROVED', findings=('d', 'l', 'p'),
            defects=('d',), later_increment=('l',), premises=('p',),
        )
        back = restored(ReviewRecord, rec.model_dump(mode='json'))
        self.assertEqual(back.defects, ('d',))
        self.assertEqual(back.later_increment, ('l',))
        self.assertEqual(back.premises, ('p',))
        self.assertEqual(back.findings, ('d', 'l', 'p'))

    def test_state_without_the_section_keys_still_loads(self) -> None:
        raw = {
            'chunk': 'm0b', 'stage': 'review-a', 'reviewer': 'sec',
            'round_no': 1, 'verdict': 'APPROVED',
            'findings': ['raised before the split'], 'turns': [],
        }
        back = restored(ReviewRecord, raw)
        self.assertEqual(back.findings, ('raised before the split',))
        self.assertEqual(back.defects, ())
        self.assertEqual(back.later_increment, ())
        self.assertEqual(back.premises, ())

    def test_a_malformed_section_entry_is_dropped_not_fatal(self) -> None:
        raw = {
            'stage': 'review-a', 'reviewer': 'sec', 'round_no': 1,
            'verdict': 'APPROVED', 'turns': [],
            'defects': ['keep', 7, None, 'also keep'],
        }
        self.assertEqual(
            restored(ReviewRecord, raw).defects, ('keep', 'also keep')
        )


if __name__ == '__main__':
    unittest.main()
