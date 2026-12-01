"""The review stage: reviewers vote on a writer's branch, by round.

Run: python -m unittest tests.test_runner_stage_review
"""

from __future__ import annotations

import threading
import unittest
from collections.abc import Callable
from unittest import mock

import click

from sbx_omnigent.pipeline.model import PipelineStage
from sbx_omnigent.runner.context import RunContext
from sbx_omnigent.runner.errors import PipelineRunError, _Blocked
from sbx_omnigent.runner.records.results import NodeResult
from sbx_omnigent.runner.review_book import ReviewBook
from sbx_omnigent.runner.stages.review import ReviewStage
from sbx_omnigent.swarm_session import SwarmSessionError

_BUILD = PipelineStage(id='build', run=('coder',), write=True)
_REVIEW = PipelineStage(id='review', run=('bugs', 'sec'), needs=('build',),
                        gate='consensus', on_block='build')
_NO_FIXER = PipelineStage(id='review', run=('bugs',), needs=('build',),
                          gate='consensus')


def _in_turn(nodes: list[tuple[str, Callable[[], None]]]) -> None:
    for _label, run in nodes:
        run()


class _ReviewTest(unittest.TestCase):
    def setUp(self) -> None:
        for target in (
            'click.echo', 'sbx_omnigent.runner.stages.review.time.sleep',
        ):
            patcher = mock.patch(target)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.wt = mock.Mock()
        self.wt.create_review_snapshot.side_effect = (
            lambda run, node, *, label: f'/w/{label}'
        )
        self.nodes = {
            'build': NodeResult('build', 'writer', branch='pl/r1/build',
                                worktree='/w/build'),
        }
        sessions = mock.Mock()
        sessions.read_transcript.return_value = []
        self.ctx = RunContext(
            config=mock.Mock(), worktrees=self.wt, sessions=sessions,
            run_id='r1', nodes=self.nodes,
            stage_by_id={s.id: s for s in (_BUILD, _REVIEW)},
            lock=threading.RLock(), max_rounds=2,
        )
        self.book = ReviewBook(
            self.ctx, progress=mock.Mock(module_id=None),
            save_state=lambda: None,
        )
        self.driver = mock.Mock()
        self.created: list[str] = []
        self.driver.create.side_effect = self._create
        self.driver.drive.return_value = 'reviewed'
        self.disposal = mock.Mock()
        #: Each round's verdicts, by reviewer.
        self.rounds: list[dict[str, str | None]] = []
        self.verdicts = mock.Mock()
        self.verdicts.resolve.side_effect = self._resolve
        self.writer = mock.Mock()
        self.disputes = mock.Mock()
        self.turns = mock.Mock()
        self.turns.instruction.return_value = 'REVIEW'

    def _create(self, agent: str, *args: object) -> str:
        session = f'sess-{agent}-{len(self.created)}'
        self.created.append(session)
        return session

    def _resolve(
        self, session: str, out: str, label: str
    ) -> tuple[str | None, str]:
        reviewer = label.rsplit('-', 1)[-1]
        verdict = self.rounds[0][reviewer]
        if reviewer == sorted(self.rounds[0])[-1]:
            self.rounds.pop(0)
        return verdict, f'{reviewer} report'

    def stage(self) -> ReviewStage:
        return ReviewStage(
            self.ctx, book=self.book, driver=self.driver,
            disposal=self.disposal, verdicts=self.verdicts,
            turns=self.turns, disputes=self.disputes, writer=self.writer,
            node_slots=threading.Semaphore(4),
            parallel=lambda label, nodes: _in_turn(nodes),
        )


class TestAnApproval(_ReviewTest):
    def test_the_branch_is_approved_and_remembered(self) -> None:
        self.rounds = [{'bugs': 'APPROVED', 'sec': 'APPROVED'}]
        self.stage().run(_REVIEW)
        self.assertEqual(self.nodes['review'].verdict, 'APPROVED')
        self.assertIn('build', self.book.reviewed_ok)
        self.writer.redrive.assert_not_called()

    def test_each_round_reads_a_snapshot_then_frees_it(self) -> None:
        self.rounds = [{'bugs': 'APPROVED', 'sec': 'APPROVED'}]
        self.stage().run(_REVIEW)
        self.wt.create_review_snapshot.assert_called_once_with(
            'r1', 'build', label='review-r1'
        )
        self.wt.dispose_node_worktrees.assert_called_once_with(
            'r1', ['review-r1']
        )
        self.assertEqual(
            {c.args[1] for c in self.driver.create.call_args_list},
            {'/w/review-r1'},
        )

    def test_late_writes_land_before_the_round(self) -> None:
        self.rounds = [{'bugs': 'APPROVED', 'sec': 'APPROVED'}]
        self.stage().run(_REVIEW)
        self.writer.reconcile_late_writes.assert_called_once_with('build')

    def test_each_reviewer_is_freed_as_it_votes(self) -> None:
        self.rounds = [{'bugs': 'APPROVED', 'sec': 'APPROVED'}]
        self.stage().run(_REVIEW)
        self.assertEqual(self.disposal.free.call_count, 2)
        self.disposal.dispose.assert_called_once_with(self.created)


class TestABlock(_ReviewTest):
    def test_only_the_blockers_findings_go_to_the_writer(self) -> None:
        self.rounds = [
            {'bugs': 'BLOCKING', 'sec': 'APPROVED'},
            {'bugs': 'APPROVED', 'sec': 'APPROVED'},
        ]
        self.stage().run(_REVIEW)
        self.writer.redrive.assert_called_once_with(
            'build', '[bugs]\nbugs report'
        )
        self.assertEqual(self.nodes['review'].verdict, 'APPROVED')

    def test_a_spent_budget_stops_the_run(self) -> None:
        self.rounds = [{'bugs': 'BLOCKING', 'sec': 'APPROVED'}] * 3
        with self.assertRaises(_Blocked):
            self.stage().run(_REVIEW)
        self.assertEqual(self.writer.redrive.call_count, 2)
        self.assertEqual(self.nodes['review'].verdict, 'BLOCKING')

    def test_nothing_to_re_drive_stops_the_run(self) -> None:
        self.ctx.stage_by_id['review'] = _NO_FIXER
        self.rounds = [{'bugs': 'BLOCKING'}]
        with self.assertRaises(_Blocked):
            self.stage().run(_NO_FIXER)
        self.writer.redrive.assert_not_called()

    def test_a_dispute_is_checked_before_any_re_drive(self) -> None:
        self.disputes.halt_on_review.side_effect = PipelineRunError('d')
        self.rounds = [{'bugs': 'BLOCKING', 'sec': 'APPROVED'}]
        with self.assertRaises(PipelineRunError):
            self.stage().run(_REVIEW)
        self.writer.redrive.assert_not_called()


class TestARoundThatDidNotConclude(_ReviewTest):
    def test_silence_reruns_the_reviewers_not_the_writer(self) -> None:
        self.rounds = [
            {'bugs': None, 'sec': 'APPROVED'},
            {'bugs': 'APPROVED', 'sec': 'APPROVED'},
        ]
        self.stage().run(_REVIEW)
        self.writer.redrive.assert_not_called()
        self.assertEqual(self.driver.create.call_count, 4)

    def test_lasting_silence_blocks_the_run_not_the_writer(self) -> None:
        self.rounds = [{'bugs': None, 'sec': 'APPROVED'}] * 4
        with self.assertRaises(_Blocked):
            self.stage().run(_REVIEW)
        self.writer.redrive.assert_not_called()

    def test_an_unverified_branch_is_not_handed_to_the_writer(self) -> None:
        self.rounds = [{'bugs': 'UNVERIFIED', 'sec': 'APPROVED'}] * 4
        with self.assertRaises(_Blocked):
            self.stage().run(_REVIEW)
        self.writer.redrive.assert_not_called()


class TestAReviewerThatDies(_ReviewTest):
    def test_it_is_retried_once_on_a_fresh_guest(self) -> None:
        self.driver.drive.side_effect = [
            SwarmSessionError('stream dropped'), 'reviewed', 'reviewed',
        ]
        self.rounds = [{'bugs': 'APPROVED', 'sec': 'APPROVED'}]
        self.stage().run(_REVIEW)
        self.assertEqual(self.driver.create.call_count, 3)
        self.assertEqual(self.nodes['review'].verdict, 'APPROVED')

    def test_a_snapshot_that_fails_stops_the_round(self) -> None:
        self.wt.create_review_snapshot.side_effect = (
            click.ClickException('git died')
        )
        self.rounds = [{'bugs': 'APPROVED', 'sec': 'APPROVED'}]
        with self.assertRaises(PipelineRunError) as caught:
            self.stage().run(_REVIEW)
        self.assertIn('could not snapshot', str(caught.exception))
        self.driver.create.assert_not_called()


if __name__ == '__main__':
    unittest.main()
