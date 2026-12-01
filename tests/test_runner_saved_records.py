"""Run state is read back leniently, and built strictly (#163).

A resumed run must not die over one bad bookkeeping entry, so every
record read back from run state puts a default in place of a malformed
value, and drops a record only when a value it cannot do without is
malformed. A record the launcher builds in Python is checked as usual.

Run: .venv/bin/python -m unittest tests.test_runner_saved_records
"""

from __future__ import annotations

import unittest

from pydantic import ValidationError

from sbx_omnigent.pipeline.model import Subtask
from sbx_omnigent.runner.parsing.dispositions import Disposition
from sbx_omnigent.runner.plan_approval.versions import PlanVersion
from sbx_omnigent.runner.records.judging import JudgePick
from sbx_omnigent.runner.records.results import NodeResult
from sbx_omnigent.runner.records.reviews import ReviewRecord
from sbx_omnigent.runner.records.saved import SavedModel
from sbx_omnigent.runner.state import RunState, decode
from sbx_omnigent.runner.state import encode as encode_state
from tests.support.records import restored

#: A value no field takes.
_DAMAGED = [[{}]]

_REVIEW = ReviewRecord(
    chunk='m1', stage='review', reviewer='bugs', round_no=2,
    verdict='BLOCKING', turns=(('user', 'go'), ('assistant', 'no')),
    findings=('a', 'b'), defects=('a',), later_increment=('b',),
    premises=('c',), environment=('d',), target='impl',
    blocking_report='report', attachments=('security/x.md',),
)
_PICK = JudgePick(
    chunk='m1', stage='pick', candidates=('impl-a', 'impl-b'),
    selected='impl-a', stated='impl-a', reasoning='a is better',
    retained=(('impl-b', '/r/impl-b.bundle'),),
    forfeited=(('impl-c', 'review-c', 3),), uncontested=False,
)
_VERSION = PlanVersion(number=1, text='# Plan', source='approved')
_DISPOSITION = Disposition(verdict='filed', reason='real')

#: One whole record of each saved kind, every field set.
_RECORDS: tuple[SavedModel, ...] = (_REVIEW, _PICK, _VERSION, _DISPOSITION)

#: A state with every key set, the version this build writes.
_STATE = RunState(
    run_id='r1',
    pipeline='demo',
    plan_of_record='# Plan',
    subtasks=[Subtask(id='m1', title='Parser')],
    active_subtask='m1',
    active_is_first=True,
    completed={'plan'},
    sessions=['s-1'],
    decisions=[('m1', 'Use ULIDs')],
    referrals=[('m1', 'Ask')],
    dispositions={'f#1': _DISPOSITION},
    blocking_claims={'f#B1': 'unpaginated'},
    harness_versions={
        'build': {'runs': 'claude', 'versions': {'claude': '2.1.325'}},
    },
    completed_chunks={'m0'},
    chunk_publishes={'m0': {'seed': 'a' * 40, 'pr': 'https://pr/1'}},
    reviewed_ok={'impl'},
    reviews=[_REVIEW],
    reader_turns={'plan': (('user', 'Plan it'),)},
    plan_history={'plan': (_VERSION,)},
    picks=[_PICK],
    last_branch_node='impl',
    published=['https://pr/1'],
    nodes={'plan': NodeResult('plan', 'reader', output='the plan')},
)


class TestAResumeReadsBackWhatWasSaved(unittest.TestCase):
    def test_every_record_round_trips(self) -> None:
        for record in _RECORDS:
            with self.subTest(type(record).__name__):
                self.assertEqual(
                    restored(type(record), record.model_dump(mode='json')),
                    record,
                )

    def test_a_key_from_a_newer_launcher_is_ignored(self) -> None:
        for record in _RECORDS:
            with self.subTest(type(record).__name__):
                saved = {**record.model_dump(mode='json'), 'later': 1}
                self.assertEqual(restored(type(record), saved), record)


class TestADamagedValueIsNotFatal(unittest.TestCase):
    def test_every_field_of_every_record(self) -> None:
        # A field the record cannot do without drops the record; any
        # other takes its default, or what RESTORED_AS says.
        for record in _RECORDS:
            model = type(record)
            for name, field in model.model_fields.items():
                with self.subTest(record=model.__name__, field=name):
                    saved = {**record.model_dump(mode='json'), name: _DAMAGED}
                    back = restored(model, saved)
                    if field.is_required() and name not in model.RESTORED_AS:
                        self.assertIsNone(back)
                        continue
                    assert back is not None
                    self.assertEqual(
                        getattr(back, name),
                        model.RESTORED_AS.get(name, field.default),
                    )

    def test_every_key_of_the_state_file(self) -> None:
        full = encode_state(_STATE)
        for key in sorted(set(full) - {'version', 'run_id'}):
            with self.subTest(key=key):
                back = decode({**full, key: _DAMAGED}, 'r1')
                name = 'picks' if key == 'judge_picks' else key
                self.assertFalse(getattr(back, name))

    def test_one_bad_entry_leaves_the_rest(self) -> None:
        full = encode_state(_STATE)
        reviews = [{'stage': 5}, *full['reviews']]
        back = decode({**full, 'reviews': reviews}, 'r1')
        self.assertEqual(back.reviews, _STATE.reviews)


class TestTheLauncherBuildsRecordsStrictly(unittest.TestCase):
    """Only reading run state is lenient: elsewhere a bad value is a
    bug, and is refused."""

    def test_a_wrong_type_is_refused(self) -> None:
        with self.assertRaises(ValidationError):
            PlanVersion.model_validate(
                {'number': '1', 'text': 't', 'source': 'approved'}
            )

    def test_an_unknown_field_is_refused(self) -> None:
        with self.assertRaises(ValidationError):
            Disposition.model_validate({'verdict': 'filed', 'because': 'x'})


if __name__ == '__main__':
    unittest.main()
