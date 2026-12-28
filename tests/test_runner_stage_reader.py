"""The reader stage: a read-only turn, and a planner's plan settled.

Run: python -m unittest tests.test_runner_stage_reader
"""

from __future__ import annotations

import threading
import unittest
from unittest import mock

import click

from sbx_omnigent.pipeline.model import PipelineStage, Subtask
from sbx_omnigent.runner.context import RunContext
from sbx_omnigent.runner.plan_approval.restored import Settled
from sbx_omnigent.runner.plan_approval.versions import PlanVersion
from sbx_omnigent.runner.progress import RunProgress
from sbx_omnigent.runner.stages.reader import ReaderStage

_PLAN = PipelineStage(id='plan', run=('planner',))

#: The module a module plan is for.
_INGEST = Subtask(id='m1', title='ingest')

_PLAN_TEXT = 'The design.\n\nSUBTASKS:\n- [core] the core\n- [cli] the cli\n'


class _ReaderTest(unittest.TestCase):
    def setUp(self) -> None:
        echo = mock.patch.object(click, 'echo')
        echo.start()
        self.addCleanup(echo.stop)
        self.planner = True
        planner = mock.patch(
            'sbx_omnigent.runner.stages.reader.is_planner',
            side_effect=lambda stage, config: self.planner,
        )
        planner.start()
        self.addCleanup(planner.stop)
        #: What happened, in order, across the collaborators.
        self.events: list[str] = []
        self.wt = mock.Mock()
        self.wt.create_node_worktree.return_value = '/w/plan'
        self.sessions = mock.Mock()
        self.sessions.read_latest_reply.return_value = _PLAN_TEXT
        self.config = mock.Mock(prewarm=False)
        self.ctx = RunContext(
            config=self.config, worktrees=self.wt, sessions=self.sessions,
            run_id='r1', nodes={}, stage_by_id={'plan': _PLAN},
            lock=threading.RLock(), max_rounds=2,
        )
        self.progress = RunProgress()
        self.driver = mock.Mock()
        self.driver.create.return_value = 's-plan'
        self.driver.drive.return_value = 'first reply'
        self.disputes = mock.Mock()
        self.ledger = mock.Mock()
        self.ledger.seed_from.side_effect = (
            lambda wt: self.events.append('seed')
        )
        self.writer = mock.Mock()
        self.plan = mock.Mock()
        self.plan.await_approval.return_value = _PLAN_TEXT
        self.plan.check.return_value = []
        self.plan.restored.return_value = None
        self.turns = mock.Mock()
        self.turns.instruction.side_effect = (
            lambda stage: self.events.append('instruct') or 'TURN'
        )

    def run_stage(
        self, *, interactive: bool = True, resume: bool = False
    ) -> None:
        ReaderStage(
            self.ctx, progress=self.progress, driver=self.driver,
            disputes=self.disputes, ledger=self.ledger, writer=self.writer,
            plan=self.plan, turns=self.turns, interactive=interactive,
            resume=resume,
        ).run(_PLAN)


class TestAReader(_ReaderTest):
    def setUp(self) -> None:
        super().setUp()
        self.planner = False

    def test_it_is_driven_once_on_a_read_only_clone(self) -> None:
        self.run_stage()
        self.driver.create.assert_called_once_with(
            'planner', '/w/plan', 'ro', 'plan'
        )
        self.driver.drive.assert_called_once_with('s-plan', 'TURN')

    def test_its_reply_is_its_output(self) -> None:
        self.run_stage()
        self.assertEqual(self.ctx.nodes['plan'].output, 'first reply')

    def test_a_dispute_in_its_reply_stops_the_run(self) -> None:
        self.run_stage()
        self.disputes.halt_on_reader.assert_called_once_with(_PLAN)

    def test_it_is_no_plan(self) -> None:
        self.run_stage()
        self.ledger.seed_from.assert_not_called()
        self.plan.await_approval.assert_not_called()
        self.assertIsNone(self.progress.plan_of_record)

    def test_a_resume_replaces_its_clone(self) -> None:
        self.run_stage(resume=True)
        self.assertTrue(
            self.wt.create_node_worktree.call_args.kwargs['replace']
        )


class TestAnApprovedPlan(_ReaderTest):
    def test_the_ledger_is_seeded_before_the_turn_is_built(self) -> None:
        self.run_stage()
        self.assertEqual(self.events, ['seed', 'instruct'])

    def test_the_approved_plan_is_the_plan_of_record(self) -> None:
        self.run_stage()
        self.plan.await_approval.assert_called_once_with(
            's-plan', _PLAN, settled=None
        )
        self.assertEqual(self.progress.plan_of_record, _PLAN_TEXT)
        self.assertEqual(self.ctx.nodes['plan'].output, _PLAN_TEXT)

    def test_its_increments_become_the_chunk_list(self) -> None:
        self.run_stage()
        self.assertEqual(
            [s.id for s in self.progress.subtasks], ['core', 'cli']
        )

    def test_a_planner_is_not_halted_as_a_reader(self) -> None:
        self.run_stage()
        self.disputes.halt_on_reader.assert_not_called()

    def test_writers_warm_while_the_human_reviews(self) -> None:
        self.config.prewarm = True
        self.run_stage()
        self.writer.prewarm.assert_called_once_with()

    def test_without_prewarm_no_writer_boots(self) -> None:
        self.run_stage()
        self.writer.prewarm.assert_not_called()


class TestAPlanSettledInAnEarlierAttempt(_ReaderTest):
    def setUp(self) -> None:
        super().setUp()
        version = PlanVersion(number=2, text=_PLAN_TEXT, source='edited')
        self.settled = Settled(version, (), 'checked')
        self.plan.restored.return_value = self.settled

    def test_a_resume_is_not_planned_again(self) -> None:
        self.run_stage(resume=True)
        self.driver.drive.assert_not_called()

    def test_it_goes_to_approval_as_settled(self) -> None:
        self.run_stage(resume=True)
        self.plan.await_approval.assert_called_once_with(
            's-plan', _PLAN, settled=self.settled
        )

    def test_its_planner_session_still_opens(self) -> None:
        self.run_stage(resume=True)
        self.driver.create.assert_called_once()

    def test_a_fresh_run_looks_for_none(self) -> None:
        self.run_stage()
        self.plan.restored.assert_not_called()

    def test_an_unattended_resume_looks_for_none(self) -> None:
        self.run_stage(interactive=False, resume=True)
        self.plan.restored.assert_not_called()


class TestAModulesPlan(_ReaderTest):
    def setUp(self) -> None:
        super().setUp()
        self.config.prewarm = True
        self.progress.start_module(_INGEST, first=True)

    def test_it_records_what_binds_later_modules(self) -> None:
        self.run_stage()
        self.ledger.record_decisions.assert_called_once_with(
            'm1', _PLAN_TEXT
        )

    def test_it_leaves_the_plan_of_record_and_chunk_list(self) -> None:
        self.run_stage()
        self.assertIsNone(self.progress.plan_of_record)
        self.assertEqual(self.progress.subtasks, [])

    def test_its_namespaced_writers_are_not_prewarmed(self) -> None:
        self.run_stage()
        self.writer.prewarm.assert_not_called()


class TestAnUnattendedPlan(_ReaderTest):
    def test_the_settled_reply_is_the_plan(self) -> None:
        self.run_stage(interactive=False)
        self.sessions.wait_for_session_idle.assert_called_once_with(
            's-plan'
        )
        self.assertEqual(self.progress.plan_of_record, _PLAN_TEXT)

    def test_no_settled_reply_falls_back_to_the_first(self) -> None:
        self.sessions.read_latest_reply.return_value = None
        self.run_stage(interactive=False)
        self.assertEqual(self.ctx.nodes['plan'].output, 'first reply')

    def test_nobody_is_asked_to_approve(self) -> None:
        self.run_stage(interactive=False)
        self.plan.await_approval.assert_not_called()

    def test_a_checks_dispute_stops_the_run(self) -> None:
        self.plan.check.return_value = [('plan-check', 'wrong table')]
        self.run_stage(interactive=False)
        self.plan.check.assert_called_once_with(_PLAN, _PLAN_TEXT)
        self.disputes.halt_on_plan.assert_called_once_with(
            _PLAN, [('plan-check', 'wrong table')]
        )


if __name__ == '__main__':
    unittest.main()
