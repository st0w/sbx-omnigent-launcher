"""What a reviewer is told: the contract, and what its verdict covers.

Run: python -m unittest tests.test_runner_review_turns
"""

from __future__ import annotations

import threading
import unittest
from unittest import mock

import click

from sbx_omnigent.pipeline.model import PipelineStage, Subtask
from sbx_omnigent.runner.briefing import Briefing
from sbx_omnigent.runner.context import RunContext
from sbx_omnigent.runner.progress import RunProgress
from sbx_omnigent.runner.prompts.plan_of_record import FOR_REVIEW
from sbx_omnigent.runner.prompts.review import (
    _REVIEW_MOUNT,
    _REVIEW_VERDICT_LINE,
)
from sbx_omnigent.runner.records.results import NodeResult
from sbx_omnigent.runner.review_turns import ReviewTurns

_BUILD = PipelineStage(id='build', run=('coder',), write=True)
_REFACTOR = PipelineStage(id='refactor', run=('ref',), write=True,
                          from_branch='build')
_REVIEW = PipelineStage(id='review', run=('bugs',), needs=('build',),
                        gate='consensus', on_block='build')
_REVIEW_REFACTOR = PipelineStage(
    id='review-r', run=('bugs',), needs=('refactor',), gate='consensus',
    on_block='refactor',
)
_ORPHAN = PipelineStage(id='orphan', run=('bugs',), gate='consensus')


class _TurnsTest(unittest.TestCase):
    def setUp(self) -> None:
        config = mock.Mock()
        config.task = 'Parse port ranges.'
        config.acceptance = None
        config.setup = None
        config.subtasks = []
        config.stages = []
        config.agents = {
            'coder': mock.Mock(template='coder'),
            'ref': mock.Mock(template='refactoring'),
            'bugs': mock.Mock(template='bug-reviewer'),
        }
        self.wt = mock.Mock()
        self.wt.node_branch.side_effect = lambda run, node: f'pl/{run}/{node}'
        self.wt.node_diff_files.return_value = {'src/b.rs', 'src/a.rs'}
        self.progress = RunProgress()
        self.nodes = {
            node: NodeResult(node, 'writer', branch=f'pl/r1/{node}')
            for node in ('build', 'refactor')
        }
        ctx = RunContext(
            config=config, worktrees=self.wt, sessions=mock.Mock(),
            run_id='r1', nodes=self.nodes,
            stage_by_id={
                s.id: s for s in (_BUILD, _REFACTOR, _REVIEW,
                                  _REVIEW_REFACTOR, _ORPHAN)
            },
            lock=threading.RLock(), max_rounds=3,
        )
        self.ledger = mock.Mock()
        self.ledger.rulings_block.return_value = '\n\nRULINGS'
        self.policy = mock.Mock()
        self.policy.guarded_block.return_value = '\n\nGUARDED'
        self.turns = ReviewTurns(
            ctx, progress=self.progress,
            briefing=Briefing(ctx, progress=self.progress),
            ledger=self.ledger, policy=self.policy,
        )

    def in_a_campaign(self) -> None:
        self.progress.active_subtask = Subtask(id='m1', title='Parser')
        self.progress.subtasks = [self.progress.active_subtask]


class TestAnImplementationReview(_TurnsTest):
    def test_it_reviews_the_tree_against_the_contract(self) -> None:
        turn = self.turns.instruction(_REVIEW)
        self.assertIn('Task:\nParse port ranges.', turn)
        self.assertIn(_REVIEW_MOUNT, turn)
        self.assertIn('against this contract', turn)
        self.assertTrue(turn.endswith(_REVIEW_VERDICT_LINE))

    def test_it_carries_the_rulings_and_the_guarded_files(self) -> None:
        turn = self.turns.instruction(_REVIEW)
        self.assertIn('RULINGS', turn)
        self.assertIn('GUARDED', turn)
        self.policy.guarded_block.assert_called_once_with(_REVIEW)

    def test_outside_a_campaign_the_scope_is_the_whole_brief(self) -> None:
        turn = self.turns.instruction(_REVIEW)
        self.assertNotIn('LATER INCREMENT', turn)
        self.assertNotIn('Scope is part of the contract', turn)

    def test_in_a_campaign_the_increment_bounds_the_verdict(self) -> None:
        self.in_a_campaign()
        turn = self.turns.instruction(_REVIEW)
        self.assertIn('BELONGING TO A LATER INCREMENT', turn)
        self.assertIn('is not a shield', turn)

    def test_a_target_not_yet_resolved_gets_this_framing(self) -> None:
        # Choosing the framing must never kill the turn.
        turn = self.turns.instruction(_ORPHAN)
        self.assertIn('against this contract', turn)


class TestARefactorReview(_TurnsTest):
    def test_its_subject_is_the_change(self) -> None:
        turn = self.turns.instruction(_REVIEW_REFACTOR)
        self.assertIn('YOUR SUBJECT IS THE CHANGE, NOT THE TREE', turn)
        self.assertNotIn('against this contract', turn)

    def test_it_lists_the_files_the_refactor_touched(self) -> None:
        turn = self.turns.refactor(_REVIEW_REFACTOR)
        self.assertIn('touched:\n  - src/a.rs\n  - src/b.rs', turn)
        self.wt.node_diff_files.assert_called_once_with(
            'r1', 'refactor', against='pl/r1/build'
        )

    def test_a_git_failure_leaves_the_list_out(self) -> None:
        self.wt.node_diff_files.side_effect = click.ClickException('git')
        turn = self.turns.refactor(_REVIEW_REFACTOR)
        self.assertNotIn('touched:', turn)
        self.assertIn('YOUR SUBJECT IS THE CHANGE', turn)

    def test_a_pre_existing_defect_is_not_its_to_block_on(self) -> None:
        self.in_a_campaign()
        turn = self.turns.refactor(_REVIEW_REFACTOR)
        self.assertIn('PRE-EXISTING', turn)
        self.assertNotIn('LATER INCREMENT', turn)


class TestThePlanOfRecord(_TurnsTest):
    """
    Reviewers judge against the plan the human approved.

    On 2026-11-20 both bug reviewers disputed four deviations from the
    brief that the owner had approved in planning, and the run halted.
    """

    def test_an_implementation_review_carries_it(self) -> None:
        self.progress.plan_of_record = 'Leap seconds roll to the next one.'
        turn = self.turns.instruction(_REVIEW)
        self.assertIn('Leap seconds roll to the next one.', turn)
        self.assertIn(FOR_REVIEW, turn)

    def test_it_comes_after_the_brief(self) -> None:
        self.progress.plan_of_record = 'THE PLAN'
        turn = self.turns.instruction(_REVIEW)
        self.assertLess(turn.index('Task:'), turn.index('THE PLAN'))

    def test_a_refactor_review_carries_it(self) -> None:
        self.progress.plan_of_record = 'Leap seconds roll to the next one.'
        turn = self.turns.instruction(_REVIEW_REFACTOR)
        self.assertIn('Leap seconds roll to the next one.', turn)
        self.assertIn(FOR_REVIEW, turn)

    def test_a_module_review_carries_its_module_s_plan(self) -> None:
        self.in_a_campaign()
        config = self.turns.ctx.config
        config.subtasks = list(self.progress.subtasks)
        config.stages = [PipelineStage(id='plan', run=('planner',))]
        config.agents['planner'] = mock.Mock(template='planner')
        self.nodes['m1-plan'] = NodeResult(
            'm1-plan', 'reader', output='The parser plan.'
        )
        self.assertIn('The parser plan.', self.turns.instruction(_REVIEW))

    def test_without_a_plan_nothing_is_said_of_one(self) -> None:
        turn = self.turns.instruction(_REVIEW)
        self.assertNotIn('plan of record', turn)
        self.assertNotIn(FOR_REVIEW, turn)


if __name__ == '__main__':
    unittest.main()
