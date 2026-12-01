"""The plan gate: approval, rewrites, versions, and the plan's checks.

Run: python -m unittest tests.test_runner_plan_approval
"""

from __future__ import annotations

import threading
import unittest
from collections.abc import Callable
from unittest import mock

from sbx_omnigent.pipeline import PipelineStage, Subtask
from sbx_omnigent.runner.context import RunContext
from sbx_omnigent.runner.errors import PipelineRunError
from sbx_omnigent.runner.plan_approval.approval import PlanApproval
from sbx_omnigent.runner.plan_approval.source import SessionApproval
from sbx_omnigent.runner.progress import RunProgress
from sbx_omnigent.runner.prompts.checks import (
    _APPROVED_AS_IS,
    _PLAN_DECISION_PHRASES,
)
from sbx_omnigent.runner.prompts.plans import consolidation_instruction
from sbx_omnigent.runner.records.results import NodeResult
from sbx_omnigent.swarm_session import PlanDecision, SwarmSessionError
from tests.support.plans import plan_text

_PLAN = PipelineStage(id='plan', run=('planner',))
_CHECK = PipelineStage(id='plan-check', run=('checker',), checks='plan')
_CHECK_B = PipelineStage(id='plan-check-b', run=('checker',), checks='plan')

#: A planner's change proposal: what a human approves after a dispute.
_PROPOSAL = 'I will change the table name in section 2. Approve?'


def _in_turn(label: str, nodes: list[tuple[str, Callable[[], None]]]) -> None:
    for _node, run in nodes:
        run()


class _GateTest(unittest.TestCase):
    def setUp(self) -> None:
        patcher = mock.patch('click.echo')
        patcher.start()
        self.addCleanup(patcher.stop)
        self.plan = plan_text(4000, 'TABLE ports')
        self.rewrite = plan_text(4000, 'TABLE port_ranges')
        self.events: list[str] = []
        self.notices: list[tuple[str, str]] = []
        self.sessions = mock.Mock()
        self.sessions.read_latest_reply.return_value = self.rewrite
        self.sessions.read_assistant_replies.return_value = []
        self.sessions.post_notice.side_effect = self._notice
        self.driver = mock.Mock()
        self.driver.drive.side_effect = (
            lambda session, text: self.events.append('drive')
        )
        self.nodes: dict[str, NodeResult] = {}
        self.wt = mock.Mock()
        self.ctx = RunContext(
            config=mock.Mock(), worktrees=self.wt,
            sessions=self.sessions, run_id='r1', nodes=self.nodes,
            stage_by_id={'plan': _PLAN}, lock=threading.RLock(),
            max_rounds=2,
        )
        self.progress = RunProgress()
        self.capture = mock.Mock()
        self.checks = mock.Mock()
        self.checks.plan_checks.return_value = []
        #: Each check's disputes, round by round.
        self.check_rounds: list[dict[str, tuple[str, ...]]] = []
        #: ``(plan, note)`` each check was given.
        self.checked: list[tuple[str, str]] = []
        self.checks.run_plan_check.side_effect = self._run_check
        self.source = mock.Mock()
        self.decisions((self.plan, 'APPROVED'))
        self.completed: set[str] = set()

    def _notice(self, session: str, headline: str, details: str = '') -> bool:
        self.events.append(f'notice {headline}')
        self.notices.append((headline, details))
        return True

    def _run_check(
        self, check: PipelineStage, plan: str, *, note: str = ''
    ) -> tuple[str, ...]:
        self.events.append('check')
        self.checked.append((plan, note))
        claims = self.check_rounds[0].pop(check.id)
        if not self.check_rounds[0]:
            self.check_rounds.pop(0)
        self.nodes[check.id] = NodeResult(
            check.id, 'check', output=f'{check.id} report'
        )
        return claims

    def gate(self) -> PlanApproval:
        return PlanApproval(
            self.ctx, progress=self.progress, driver=self.driver,
            capture=self.capture, checks=self.checks, source=self.source,
            parallel=_in_turn, complete=self.completed.update,
        )

    def approve(self) -> str:
        return self.gate().await_approval('s-plan', _PLAN)

    def decisions(self, *pairs: tuple[str, str]) -> None:
        self.source.wait.side_effect = [
            PlanDecision(text, phrase) for text, phrase in pairs
        ]

    def with_checks(self, *checks: PipelineStage) -> None:
        self.checks.plan_checks.return_value = list(checks)

    def headlines(self) -> list[str]:
        return [headline for headline, _details in self.notices]


class TestAnApprovedPlan(_GateTest):
    """The text the human approved is the plan, as it stands."""

    def test_is_version_1_byte_for_byte(self) -> None:
        self.assertEqual(self.approve(), self.plan)

    def test_drives_no_rewrite(self) -> None:
        self.approve()
        self.driver.drive.assert_not_called()

    def test_only_the_plain_phrase_releases_the_gate(self) -> None:
        self.approve()
        self.source.wait.assert_called_once_with('s-plan', ('APPROVED',))

    def test_is_shown_as_kept_exactly(self) -> None:
        self.approve()
        self.assertIn(
            'Plan version 1: the text you approved, kept exactly as '
            'written', self.headlines(),
        )

    def test_is_kept_in_the_run_folder(self) -> None:
        self.approve()
        self.wt.write_run_artifact.assert_called_once_with(
            'r1', 'plans/plan/v1.md', self.plan
        )


class TestAConversationalApproval(_GateTest):
    """An approval of a message that is not the plan needs a rewrite,
    and the rewrite needs an approval of its own."""

    def setUp(self) -> None:
        super().setUp()
        self.decisions(
            (_PROPOSAL, 'APPROVED'), (self.rewrite, 'APPROVED'),
        )

    def test_drives_one_rewrite_turn(self) -> None:
        self.approve()
        self.driver.drive.assert_called_once_with(
            's-plan', consolidation_instruction(None)
        )

    def test_the_rewrite_is_read_from_the_settled_session(self) -> None:
        # Before the turn, so it does not race the reply to APPROVED;
        # after it, because an agy reply lags its turn.
        self.approve()
        self.assertEqual(
            self.sessions.wait_for_session_idle.call_args_list,
            [mock.call('s-plan'), mock.call('s-plan')],
        )

    def test_in_a_module_the_rewrite_is_of_that_module(self) -> None:
        module = Subtask('m0', 'core')
        self.progress.active_subtask = module
        self.approve()
        self.driver.drive.assert_called_once_with(
            's-plan', consolidation_instruction(module)
        )

    def test_the_rewrite_waits_for_its_own_approval(self) -> None:
        self.assertEqual(self.approve(), self.rewrite)
        self.assertEqual(self.source.wait.call_count, 2)

    def test_the_rewrite_is_shown_for_approval(self) -> None:
        self.approve()
        self.assertIn(
            'Your move: approve the plan the planner just wrote '
            '(version 1)', self.headlines(),
        )

    def test_a_short_reply_approves_the_plan_recovered(self) -> None:
        # The planner only acknowledged; the plan was its earlier reply.
        self.sessions.read_latest_reply.return_value = 'Approved, frozen.'
        self.sessions.read_assistant_replies.return_value = [self.rewrite]
        self.decisions(
            (_PROPOSAL, 'APPROVED'), ('Approved, frozen.', 'APPROVED'),
        )
        self.assertEqual(self.approve(), self.rewrite)

    def test_no_plan_anywhere_stops_the_run(self) -> None:
        self.sessions.read_latest_reply.return_value = None
        with self.assertRaises(PipelineRunError):
            self.approve()

    def test_talk_after_the_rewrite_rewrites_again(self) -> None:
        self.decisions(
            (_PROPOSAL, 'APPROVED'), ('One more change?', 'APPROVED'),
            (self.rewrite, 'APPROVED'),
        )
        self.approve()
        self.assertEqual(self.driver.drive.call_count, 2)


class TestApprovalWithChecks(_GateTest):
    def setUp(self) -> None:
        super().setUp()
        self.with_checks(_CHECK)

    def test_the_override_phrase_is_accepted_too(self) -> None:
        self.check_rounds = [{'plan-check': ()}]
        self.approve()
        self.source.wait.assert_called_once_with(
            's-plan', _PLAN_DECISION_PHRASES
        )

    def test_a_clean_check_makes_the_plan_final(self) -> None:
        self.check_rounds = [{'plan-check': ()}]
        self.assertEqual(self.approve(), self.plan)
        self.assertEqual(self.source.wait.call_count, 1)

    def test_override_before_any_dispute_still_checks(self) -> None:
        self.decisions((self.plan, _APPROVED_AS_IS))
        self.check_rounds = [{'plan-check': ()}]
        self.approve()
        self.checks.run_plan_check.assert_called_once()

    def test_a_dispute_reopens_approval_and_rechecks(self) -> None:
        self.decisions((self.plan, 'APPROVED'), (self.rewrite, 'APPROVED'))
        self.check_rounds = [{'plan-check': ('wrong table',)},
                             {'plan-check': ()}]
        self.assertEqual(self.approve(), self.rewrite)
        self.assertEqual(self.checks.run_plan_check.call_count, 2)

    def test_the_planner_is_given_the_reports(self) -> None:
        self.decisions((self.plan, 'APPROVED'), (self.rewrite, 'APPROVED'))
        self.check_rounds = [{'plan-check': ('wrong table',)},
                             {'plan-check': ()}]
        self.approve()
        told = self.driver.drive.call_args_list[0].args[1]
        self.assertIn('--- plan-check ---\nplan-check report', told)

    def test_override_after_a_dispute_accepts_the_checked_version(
        self,
    ) -> None:
        # The planner's last message is conversational; "as it stands"
        # is the version just checked, never a rewrite of it.
        self.decisions((self.plan, 'APPROVED'), (_PROPOSAL, _APPROVED_AS_IS))
        self.check_rounds = [{'plan-check': ('wrong table',)}]
        self.assertEqual(self.approve(), self.plan)
        self.assertEqual(self.checks.run_plan_check.call_count, 1)
        self.assertNotIn(
            mock.call('s-plan', consolidation_instruction(None)),
            self.driver.drive.call_args_list,
        )


class TestWhatTheCheckerIsGiven(_GateTest):
    def setUp(self) -> None:
        super().setUp()
        self.with_checks(_CHECK)
        self.decisions((self.plan, 'APPROVED'), (self.rewrite, 'APPROVED'))
        self.check_rounds = [{'plan-check': ('wrong table',)},
                             {'plan-check': ()}]
        self.approve()

    def test_the_version_it_checks(self) -> None:
        self.assertEqual(
            [plan for plan, _note in self.checked], [self.plan, self.rewrite]
        )

    def test_a_first_check_is_told_so(self) -> None:
        self.assertIn('version 1 of the plan', self.checked[0][1])
        self.assertIn('the first check of it', self.checked[0][1])

    def test_a_recheck_gets_the_diff_since_the_last_check(self) -> None:
        note = self.checked[1][1]
        self.assertIn('--- What changed since version 1 ---', note)
        self.assertIn('-TABLE ports', note)
        self.assertIn('+TABLE port_ranges', note)


class TestARoundChangesOnlyWhatWasApproved(_GateTest):
    """A change to one section leaves every other one as it was."""

    def test_the_other_sections_are_byte_identical(self) -> None:
        sections = ['## One\nfirst', '## Two\nsecond', '## Three\nthird']
        v1 = plan_text(4000) + '\n\n' + '\n\n'.join(sections)
        v2 = v1.replace('## Two\nsecond', '## Two\nsecond, revised')
        self.with_checks(_CHECK)
        self.decisions((v1, 'APPROVED'), (v2, 'APPROVED'))
        self.check_rounds = [{'plan-check': ('two is wrong',)},
                             {'plan-check': ()}]
        self.assertEqual(self.approve(), v2)
        note = self.checked[1][1]
        changed = [
            line for line in note.splitlines()
            if line.startswith(('+', '-'))
            and not line.startswith(('+++', '---'))
        ]
        self.assertEqual(changed, ['-second', '+second, revised'])


class TestARewriteAfterADispute(_GateTest):
    """The fallback: a rewrite is shown, with every change, before any
    check reads it."""

    def setUp(self) -> None:
        super().setUp()
        self.with_checks(_CHECK)
        self.decisions(
            (self.plan, 'APPROVED'), (_PROPOSAL, 'APPROVED'),
            (self.rewrite, 'APPROVED'),
        )
        self.check_rounds = [{'plan-check': ('wrong table',)},
                             {'plan-check': ()}]

    def test_a_removed_passage_is_shown_before_the_check(self) -> None:
        self.approve()
        shown = next(
            i for i, event in enumerate(self.events)
            if event.startswith('notice Your move: approve the rewrite')
        )
        checks = [i for i, event in enumerate(self.events) if event == 'check']
        self.assertLess(shown, checks[1])
        details = next(
            d for h, d in self.notices
            if h.startswith('Your move: approve the rewrite')
        )
        self.assertIn('-TABLE ports', details)

    def test_it_is_checked_only_once_approved(self) -> None:
        self.approve()
        self.assertEqual(self.checks.run_plan_check.call_count, 2)
        self.assertEqual(self.source.wait.call_count, 3)

    def test_a_rewrite_unchanged_says_so_and_waits(self) -> None:
        self.sessions.read_latest_reply.return_value = self.plan
        self.decisions(
            (self.plan, 'APPROVED'), (_PROPOSAL, 'APPROVED'),
            (self.rewrite, 'APPROVED'),
        )
        self.approve()
        self.assertTrue(any(
            h.startswith("The planner's rewrite is version 1 unchanged")
            for h in self.headlines()
        ))

    def test_each_version_and_its_diff_are_kept(self) -> None:
        self.approve()
        paths = {c.args[1] for c in self.wt.write_run_artifact.call_args_list}
        self.assertEqual(paths, {
            'plans/plan/v1.md', 'plans/plan/v2.md', 'plans/plan/v2.diff',
        })


class TestTheWaitIsLost(_GateTest):
    def test_ctrl_c_keeps_the_conversation(self) -> None:
        self.source.wait.side_effect = KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.approve()
        self.capture.turn.assert_called_once_with(
            's-plan', 'interrupted (Ctrl-C) awaiting plan approval'
        )

    def test_a_lost_session_keeps_the_conversation(self) -> None:
        self.source.wait.side_effect = SwarmSessionError('session gone')
        with self.assertRaises(SwarmSessionError):
            self.approve()
        self.capture.turn.assert_called_once_with(
            's-plan', 'the planner session went away awaiting plan approval'
        )


class TestCheckingAPlan(_GateTest):
    def test_every_check_naming_the_plan_runs(self) -> None:
        self.with_checks(_CHECK, _CHECK_B)
        self.check_rounds = [{'plan-check': (), 'plan-check-b': ()}]
        self.gate().check(_PLAN, 'the plan', note='NOTE')
        self.assertEqual(
            self.checked, [('the plan', 'NOTE'), ('the plan', 'NOTE')]
        )

    def test_disputes_come_back_check_by_check(self) -> None:
        self.with_checks(_CHECK, _CHECK_B)
        self.check_rounds = [{'plan-check': ('a', 'b'),
                              'plan-check-b': ('c',)}]
        self.assertEqual(
            self.gate().check(_PLAN, 'the plan'),
            [('plan-check', 'a'), ('plan-check', 'b'),
             ('plan-check-b', 'c')],
        )

    def test_the_checks_are_marked_complete(self) -> None:
        self.with_checks(_CHECK, _CHECK_B)
        self.check_rounds = [{'plan-check': (), 'plan-check-b': ()}]
        self.gate().check(_PLAN, 'the plan')
        self.assertEqual(self.completed, {'plan-check', 'plan-check-b'})

    def test_a_plan_no_check_names_passes(self) -> None:
        self.assertEqual(self.gate().check(_PLAN, 'the plan'), [])


class TestTheRewriteScope(unittest.TestCase):
    def test_a_module_planner_designs_only_its_module(self) -> None:
        told = consolidation_instruction(Subtask('m6a', 'ingest the feed'))
        self.assertIn('module [m6a] — ingest the feed', told)

    def test_a_module_planner_hands_on_its_decisions(self) -> None:
        told = consolidation_instruction(Subtask('m6a', 'ingest the feed'))
        self.assertIn('DECISIONS FOR LATER MODULES:', told)

    def test_a_module_planner_lists_no_increments(self) -> None:
        told = consolidation_instruction(Subtask('m6a', 'ingest the feed'))
        self.assertNotIn('SUBTASKS:', told)


class TestTheSessionSource(unittest.TestCase):
    def test_it_waits_on_the_phrases_given(self) -> None:
        sessions = mock.Mock()
        sessions.wait_for_plan_decision.return_value = PlanDecision(
            'the plan', 'APPROVED'
        )
        decision = SessionApproval(sessions).wait('s-plan', ('APPROVED',))
        sessions.wait_for_plan_decision.assert_called_once_with(
            's-plan', approval_phrases=('APPROVED',)
        )
        self.assertEqual(decision.phrase, 'APPROVED')


if __name__ == '__main__':
    unittest.main()
