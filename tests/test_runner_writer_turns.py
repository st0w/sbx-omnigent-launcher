"""What a writer is told: its first turn, and each fix turn after.

Run: python -m unittest tests.test_runner_writer_turns
"""

from __future__ import annotations

import threading
import unittest
from unittest import mock

from sbx_omnigent.pipeline.model import PipelineStage, Subtask
from sbx_omnigent.runner.briefing import Briefing
from sbx_omnigent.runner.context import RunContext
from sbx_omnigent.runner.progress import RunProgress
from sbx_omnigent.runner.prompts.writer import (
    _FROZEN_TESTS_CONTRACT,
    _WRITER_BUILD,
)
from sbx_omnigent.runner.records.results import NodeResult
from sbx_omnigent.runner.stage_kinds import (
    is_planner,
    is_refactor,
    is_test_writer,
)
from sbx_omnigent.runner.writer_turns import WriterTurns, refactor_contract

_TESTS = PipelineStage(id='tests', run=('tw',), write=True)
_BUILD = PipelineStage(id='build', run=('coder',), write=True,
                       from_branch='tests')
_PLAIN = PipelineStage(id='plain', run=('coder',), write=True)
_REFACTOR = PipelineStage(id='refactor', run=('ref',), write=True,
                          from_branch='plain')
_PLAN = PipelineStage(id='plan', run=('planner',))
_IDLE = PipelineStage(id='idle')
_STAGES = (_TESTS, _BUILD, _PLAIN, _REFACTOR, _PLAN, _IDLE)


def _config() -> mock.Mock:
    config = mock.Mock()
    config.task = 'Parse port ranges.'
    config.acceptance = 'Rejects 0.'
    config.setup = 'Install cargo.'
    config.agents = {
        'tw': mock.Mock(template='tdd-writer'),
        'coder': mock.Mock(template='coder'),
        'ref': mock.Mock(template='refactoring'),
        'planner': mock.Mock(template='planner'),
    }
    return config


class _TurnsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.config = _config()
        self.progress = RunProgress()
        self.nodes: dict[str, NodeResult] = {
            node: NodeResult(node, 'writer', branch=f'pl/r1/{node}')
            for node in ('tests', 'plain')
        }
        ctx = RunContext(
            config=self.config, worktrees=mock.Mock(), sessions=mock.Mock(),
            run_id='r1', nodes=self.nodes,
            stage_by_id={s.id: s for s in _STAGES},
            lock=threading.RLock(), max_rounds=3,
        )
        self.turns = WriterTurns(
            ctx, progress=self.progress,
            briefing=Briefing(ctx, progress=self.progress),
        )

    def in_a_campaign(self) -> None:
        self.progress.active_subtask = Subtask(id='m1', title='Parser')
        self.progress.subtasks = [self.progress.active_subtask]


class TestTheFirstTurn(_TurnsTest):
    def test_an_implementer_is_given_the_task_to_build(self) -> None:
        turn = self.turns.first(_PLAIN)
        self.assertIn('Task:\nParse port ranges.', turn)
        self.assertIn(_WRITER_BUILD, turn)
        self.assertNotIn('BINDING CONTRACT', turn)

    def test_one_seeded_from_tests_is_held_to_them(self) -> None:
        self.assertIn('BINDING CONTRACT', self.turns.first(_BUILD))

    def test_a_test_writer_is_asked_for_tests_only(self) -> None:
        turn = self.turns.first(_TESTS)
        self.assertIn('Write a failing TEST SUITE', turn)
        self.assertIn(_FROZEN_TESTS_CONTRACT, turn)
        self.assertIn('encode every clause as tests):\nRejects 0.', turn)
        self.assertNotIn('Task:\n', turn)

    def test_a_refactorer_is_asked_to_clean_up(self) -> None:
        turn = self.turns.first(_REFACTOR)
        self.assertIn(refactor_contract(), turn)
        self.assertIn('do NOT re-implement it', turn)
        self.assertIn('PRESERVE (acceptance contract):\nRejects 0.', turn)

    def test_every_framing_carries_the_setup_note(self) -> None:
        for stage in (_PLAIN, _TESTS, _REFACTOR):
            with self.subTest(stage=stage.id):
                self.assertIn('Install cargo.', self.turns.first(stage))

    def test_an_upstream_reader_s_design_is_passed_on(self) -> None:
        self.nodes['plan'] = NodeResult('plan', 'reader', output='D1')
        stage = PipelineStage(id='solo', run=('coder',), write=True,
                              needs=('plan',))
        self.assertIn('--- Design from plan ---\nD1', self.turns.first(stage))


class TestAFixTurn(_TurnsTest):
    def test_it_carries_the_findings(self) -> None:
        turn = self.turns.fix(_PLAIN, '- the parser rejects 1')
        self.assertIn('- the parser rejects 1', turn)
        self.assertIn('BLOCKING', turn)

    def test_a_refactorer_s_restates_its_contract(self) -> None:
        turn = self.turns.fix(_REFACTOR, 'f')
        self.assertTrue(turn.startswith(refactor_contract()))

    def test_a_test_writer_s_restates_the_frozen_tests(self) -> None:
        turn = self.turns.fix(_TESTS, 'f')
        self.assertTrue(turn.startswith(_FROZEN_TESTS_CONTRACT))

    def test_an_implementer_s_carries_no_contract(self) -> None:
        self.assertEqual(
            self.turns.fix(_PLAIN, 'f'), self.turns.fix_body('f')
        )

    def test_a_finding_may_be_deferred_only_in_a_campaign(self) -> None:
        self.assertNotIn('DEFERRED:', self.turns.fix_body('f'))
        self.in_a_campaign()
        self.assertIn('DEFERRED: [<increment-id>]', self.turns.fix_body('f'))


class TestTheRoles(unittest.TestCase):
    def test_each_role_is_read_from_its_agent_s_template(self) -> None:
        config = _config()
        for check, yes, no in (
            (is_test_writer, _TESTS, _PLAIN),
            (is_refactor, _REFACTOR, _PLAIN),
            (is_planner, _PLAN, _PLAIN),
        ):
            with self.subTest(check=check.__name__):
                self.assertTrue(check(yes, config))
                self.assertFalse(check(no, config))

    def test_a_stage_without_an_agent_has_no_role(self) -> None:
        config = _config()
        for check in (is_test_writer, is_refactor, is_planner):
            with self.subTest(check=check.__name__):
                self.assertFalse(check(_IDLE, config))

    def test_an_unknown_agent_has_no_role(self) -> None:
        stage = PipelineStage(id='x', run=('ghost',), write=True)
        self.assertFalse(is_refactor(stage, _config()))


if __name__ == '__main__':
    unittest.main()
