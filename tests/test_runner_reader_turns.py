"""What a reader is told: a planner's design turn, or a reader's task.

Run: python -m unittest tests.test_runner_reader_turns
"""

from __future__ import annotations

import threading
import unittest
from unittest import mock

from sbx_omnigent.pipeline.model import PipelineStage, Subtask
from sbx_omnigent.runner.context import RunContext
from sbx_omnigent.runner.progress import RunProgress
from sbx_omnigent.runner.reader_turns import ReaderTurns

_STAGE = PipelineStage(id='plan', run=('planner',))

#: The module a module planner designs.
_INGEST = Subtask(id='m1', title='ingest')


class _TurnsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.planner = True
        planner = mock.patch(
            'sbx_omnigent.runner.reader_turns.is_planner',
            side_effect=lambda stage, config: self.planner,
        )
        planner.start()
        self.addCleanup(planner.stop)
        self.config = mock.Mock(task='Add parse_ports.', acceptance=None)
        self.ctx = RunContext(
            config=self.config, worktrees=mock.Mock(),
            sessions=mock.Mock(), run_id='r1', nodes={}, stage_by_id={},
            lock=threading.RLock(), max_rounds=2,
        )
        self.progress = RunProgress()
        self.briefing = mock.Mock()
        self.briefing.reader_context.return_value = 'UPSTREAM'
        self.briefing.task_block.return_value = 'TASK'
        self.briefing.module_table.return_value = 'TABLE'
        self.ledger = mock.Mock()
        self.ledger.planner_block.return_value = ''

    def told(self, *, interactive: bool = True) -> str:
        return ReaderTurns(
            self.ctx, progress=self.progress, briefing=self.briefing,
            ledger=self.ledger, interactive=interactive,
        ).instruction(_STAGE)


class TestAReader(_TurnsTest):
    def test_it_gets_the_task_and_the_upstream_designs(self) -> None:
        self.planner = False
        self.assertEqual(self.told(), 'TASK\n\nUPSTREAM')

    def test_with_nothing_upstream_it_gets_the_task_alone(self) -> None:
        self.planner = False
        self.briefing.reader_context.return_value = ''
        self.assertEqual(self.told(), 'TASK')


class TestAPlanner(_TurnsTest):
    def test_it_is_asked_to_plan_not_build(self) -> None:
        told = self.told()
        self.assertTrue(told.startswith('Produce a DESIGN PLAN'))
        self.assertIn('Feature to plan:\nAdd parse_ports.', told)

    def test_an_interactive_one_is_told_a_human_is_there(self) -> None:
        self.assertIn('A human reviewer is in this session', self.told())

    def test_an_unattended_one_is_not(self) -> None:
        self.assertNotIn(
            'A human reviewer', self.told(interactive=False)
        )

    def test_it_gets_the_acceptance_contract(self) -> None:
        self.config.acceptance = 'Every port parses.'
        self.assertIn(
            'Acceptance contract (satisfy every clause):\n'
            'Every port parses.',
            self.told(),
        )

    def test_a_module_planner_designs_its_module(self) -> None:
        self.progress.start_module(_INGEST, first=True)
        told = self.told()
        self.assertIn('Module to design: [m1] ingest', told)
        self.assertIn('TABLE', told)

    def test_a_module_planner_gets_the_binding_decisions(self) -> None:
        self.progress.start_module(
            Subtask(id='m2', title='export'), first=False
        )
        self.ledger.planner_block.return_value = '- use UTC'
        self.assertIn('BINDING', self.told())
        self.assertIn('- use UTC', self.told())



class TestWhatTheApprovedPlanEndsWith(_TurnsTest):
    """
    The plan the human approves is kept as written, so its first turn
    says how it ends. Only a rewrite after the approval used to ask.
    """

    def test_it_is_told_its_last_message_is_what_is_approved(self) -> None:
        self.assertIn('make that message the complete plan', self.told())

    def test_a_flat_plan_lists_its_increments(self) -> None:
        self.assertIn('"SUBTASKS:"', self.told())

    def test_a_module_plan_hands_on_its_decisions(self) -> None:
        self.progress.start_module(_INGEST, first=True)
        told = self.told()
        self.assertIn('DECISIONS FOR LATER MODULES:', told)
        self.assertNotIn('SUBTASKS:', told)

    def test_an_unattended_planner_is_not_asked(self) -> None:
        # Unchanged: nothing rewrote an unattended plan either.
        self.assertNotIn('SUBTASKS:', self.told(interactive=False))


if __name__ == '__main__':
    unittest.main()
