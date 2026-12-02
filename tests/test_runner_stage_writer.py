"""The writer stage: a writer's turn, driven to a committed branch.

Run: python -m unittest tests.test_runner_stage_writer
"""

from __future__ import annotations

import threading
import unittest
from unittest import mock

import click

from sbx_omnigent.pipeline.model import PipelineStage
from sbx_omnigent.runner.context import RunContext
from sbx_omnigent.runner.errors import PipelineRunError
from sbx_omnigent.runner.idle_writers import IdleWriters
from sbx_omnigent.runner.progress import RunProgress
from sbx_omnigent.runner.prompts.writer import (
    _WRITER_FINISH,
    _WRITER_FINISH_ASK,
)
from sbx_omnigent.runner.records.results import NodeResult
from sbx_omnigent.runner.session_registry import SessionRegistry
from sbx_omnigent.runner.stages.writer import WriterStage
from sbx_omnigent.swarm_session import (
    SwarmRunnerUnavailable,
    SwarmSessionError,
    SwarmTurnTimeout,
)

_TESTS = PipelineStage(id='tests', run=('tw',), write=True)
_BUILD = PipelineStage(id='build', run=('coder',), write=True,
                       from_branch='tests')
_SOLO = PipelineStage(id='solo', run=('coder',), write=True)
_NEEDS = PipelineStage(id='impl', run=('coder',), write=True,
                       needs=('tests',))
_DONE = 'Implemented.\n\nWORK COMPLETE'


class _WriterTest(unittest.TestCase):
    def setUp(self) -> None:
        for target in (
            'click.echo', 'sbx_omnigent.runner.stages.writer.time.sleep',
        ):
            patcher = mock.patch(target)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.wt = mock.Mock()
        self.wt.create_node_worktree.side_effect = (
            lambda run, node, **kw: f'/w/{node}'
        )
        self.wt.node_branch.side_effect = lambda run, node: f'pl/{run}/{node}'
        self.nodes: dict[str, NodeResult] = {}
        self.driver = mock.Mock()
        self.sessions = iter(f'sess-{n}' for n in range(1, 10))
        self.driver.create.side_effect = lambda *a: next(self.sessions)
        #: The writer's successive replies, or exceptions to raise.
        self.replies: list[str | Exception] = []
        self.driver.drive.side_effect = self._reply
        self.disposal = mock.Mock()
        self.disposal.free.return_value = True
        self.book = mock.Mock()
        self.book.reviewed_ok = {'build'}
        self.turns = mock.Mock()
        self.turns.first.return_value = 'FIRST'
        self.turns.fix.return_value = 'FIX'
        self.order: list[str] = []
        self.wt.commit_node.side_effect = (
            lambda *a, **kw: self.order.append(f'commit {kw["message"]}')
        )
        self.disputes = mock.Mock()
        self.disputes.halt_on_writer.side_effect = (
            lambda stage: self.order.append('disputes')
        )
        self.policy = mock.Mock()
        self.policy.enforce.side_effect = (
            lambda stage: self.order.append('policy')
        )
        self.progress = RunProgress()
        self.capture = mock.Mock()

    def _reply(self, *args: object, **kwargs: object) -> str:
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    def stage(self, *, resume: bool = False) -> WriterStage:
        ctx = RunContext(
            config=mock.Mock(), worktrees=self.wt, sessions=mock.Mock(),
            run_id='r1', nodes=self.nodes,
            stage_by_id={s.id: s for s in (_TESTS, _BUILD, _SOLO, _NEEDS)},
            lock=threading.RLock(), max_rounds=3,
        )
        self.registry = SessionRegistry()
        self.idle = IdleWriters(
            ctx, registry=self.registry, disposal=self.disposal,
            reconcile=lambda _node: None,
        )
        return WriterStage(
            ctx, progress=self.progress, book=self.book,
            driver=self.driver, disposal=self.disposal,
            capture=self.capture, disputes=self.disputes,
            policy=self.policy, turns=self.turns,
            idle=self.idle, resume=resume,
        )

    def sent(self) -> list[str]:
        return [c.args[1] for c in self.driver.drive.call_args_list]

    def with_tests_branch(self) -> None:
        self.nodes['tests'] = NodeResult(
            'tests', 'writer', branch='pl/r1/tests'
        )


class TestAWriterThatFinishes(_WriterTest):
    def test_its_turn_is_committed_then_checked(self) -> None:
        self.replies = [_DONE]
        self.stage().run(_SOLO)
        self.assertEqual(
            self.order, ['commit solo: implement', 'disputes', 'policy']
        )
        self.assertEqual(self.sent(), ['FIRST' + _WRITER_FINISH])
        self.assertEqual(self.progress.last_branch_node, 'solo')

    def test_the_commit_is_attributed_to_the_node(self) -> None:
        self.replies = [_DONE]
        self.stage().run(_SOLO)
        author = self.wt.commit_node.call_args.kwargs['author']
        self.assertEqual(author, 'solo <solo@pipeline.local>')

    def test_its_clone_is_seeded_from_the_branch_it_inherits(self) -> None:
        self.with_tests_branch()
        self.replies = [_DONE]
        self.stage().run(_BUILD)
        self.assertEqual(
            self.wt.create_node_worktree.call_args.kwargs['from_node'],
            'tests',
        )

    def test_a_pre_warmed_writer_is_reseeded_not_recut(self) -> None:
        self.with_tests_branch()
        self.nodes['build'] = NodeResult(
            'build', 'writer', worktree='/w/build', session='sess-0'
        )
        self.replies = [_DONE]
        self.stage().run(_BUILD)
        self.wt.create_node_worktree.assert_not_called()
        self.wt.reseed_node_worktree.assert_called_once_with(
            'r1', 'build', 'tests'
        )


class TestAWriterThatDoesNotSayItFinished(_WriterTest):
    def test_it_is_asked_once_to_finish(self) -> None:
        self.replies = ['Done, I think.', _DONE]
        self.stage().run(_SOLO)
        self.assertEqual(self.sent()[1], _WRITER_FINISH_ASK)
        self.assertIn('commit solo: implement', self.order)

    def test_a_second_silence_stops_the_run_and_keeps_the_work(
        self,
    ) -> None:
        self.replies = ['Done, I think.', 'Still going.']
        with self.assertRaises(PipelineRunError) as caught:
            self.stage().run(_SOLO)
        self.assertIn('did not finish its turn', str(caught.exception))
        self.assertEqual(
            self.order,
            ['commit solo: partial work (turn did not complete)'],
        )
        self.capture.turn.assert_called_once()

    def test_a_dispute_is_never_asked_again(self) -> None:
        self.replies = ['DISPUTED: the contract asks for two things']
        self.stage().run(_SOLO)
        self.assertEqual(len(self.sent()), 1)


class TestALostTurn(_WriterTest):
    def test_it_is_retried_once_on_a_fresh_vm(self) -> None:
        self.replies = [SwarmSessionError('connection reset'), _DONE]
        self.stage().run(_SOLO)
        self.disposal.free.assert_called_once()
        self.assertEqual(self.driver.create.call_count, 2)
        self.assertEqual(
            self.order[0],
            'commit solo: partial work (turn did not complete)',
        )

    def test_a_second_loss_is_not_retried(self) -> None:
        self.replies = [SwarmSessionError('a'), SwarmSessionError('b')]
        with self.assertRaises(SwarmSessionError):
            self.stage().run(_SOLO)
        self.assertEqual(self.driver.create.call_count, 2)

    def test_a_timeout_is_not_retried(self) -> None:
        self.replies = [SwarmTurnTimeout('ran out of time')]
        with self.assertRaises(SwarmTurnTimeout):
            self.stage().run(_SOLO)
        self.disposal.free.assert_not_called()

    def test_no_retry_when_its_vm_cannot_be_freed(self) -> None:
        # Two agents would be writing into one tree.
        self.disposal.free.return_value = False
        self.replies = [SwarmSessionError('connection reset')]
        with self.assertRaises(SwarmSessionError):
            self.stage().run(_SOLO)
        self.assertEqual(self.driver.create.call_count, 1)

    def test_a_vm_that_never_started_spends_a_launch(self) -> None:
        unavailable = SwarmRunnerUnavailable('runner_unavailable')
        self.replies = [unavailable, unavailable, SwarmSessionError('x'),
                        _DONE]
        self.stage().run(_SOLO)
        self.assertEqual(self.driver.create.call_count, 4)


class TestARedrive(_WriterTest):
    def setUp(self) -> None:
        super().setUp()
        self.nodes['solo'] = NodeResult(
            'solo', 'writer', worktree='/w/solo', session='sess-0'
        )

    def test_it_sends_the_fix_turn_and_commits(self) -> None:
        self.replies = [_DONE]
        self.stage().redrive('solo', '- a finding')
        self.turns.fix.assert_called_once_with(_SOLO, '- a finding')
        self.assertEqual(self.sent(), ['FIX' + _WRITER_FINISH])
        self.assertEqual(self.order, ['commit solo: address review'])

    def test_a_turn_the_caller_wrote_is_sent_as_is(self) -> None:
        self.replies = [_DONE]
        self.stage().redrive(
            'solo', 'f', message='solo: retry', instruction='DO X'
        )
        self.turns.fix.assert_not_called()
        self.assertEqual(self.sent(), ['DO X' + _WRITER_FINISH])
        self.assertEqual(self.order, ['commit solo: retry'])

    def test_the_branch_no_longer_counts_as_reviewed(self) -> None:
        self.book.reviewed_ok = {'solo'}
        self.replies = [_DONE]
        self.stage().redrive('solo', 'f')
        self.assertNotIn('solo', self.book.reviewed_ok)

    def test_it_is_not_freed_while_it_is_driven(self) -> None:
        stage = self.stage()
        self.registry.sessions.append('sess-0')
        self.idle.keep('solo')
        freed: list[list[str]] = []

        def reply(*_a: object, **_kw: object) -> str:
            freed.append(self.idle.free())
            return _DONE

        self.driver.drive.side_effect = reply
        stage.redrive('solo', 'f')
        self.assertEqual(freed, [[]])
        self.assertEqual(self.idle.free(), ['solo'])

    def test_a_restored_writer_gets_a_session_on_its_worktree(
        self,
    ) -> None:
        self.nodes['solo'].session = None
        self.replies = [_DONE]
        self.stage().redrive('solo', 'f')
        self.driver.create.assert_called_once_with(
            'coder', '/w/solo', 'rw', 'solo'
        )


class TestProvisioning(_WriterTest):
    def test_a_writer_whose_needed_branch_is_lost_is_refused(
        self,
    ) -> None:
        with self.assertRaises(PipelineRunError) as caught:
            self.stage().provision(_NEEDS)
        self.assertIn("inherits from 'tests'", str(caught.exception))
        self.wt.create_node_worktree.assert_not_called()

    def test_pre_warming_skips_a_writer_whose_seed_has_no_branch(
        self,
    ) -> None:
        writer = self.stage()
        writer.ctx.config.stages = (_SOLO, _BUILD)
        with mock.patch(
            'sbx_omnigent.runner.stages.writer._iter_stages',
            side_effect=lambda stages: iter(stages),
        ):
            writer.prewarm()
        self.assertEqual(writer.prewarmed, {'solo'})
        self.assertEqual(sorted(self.nodes), ['solo'])

    def test_a_failed_salvage_never_masks_the_turn_s_error(self) -> None:
        self.wt.commit_node.side_effect = click.ClickException('git died')
        self.replies = [SwarmTurnTimeout('ran out of time')]
        with self.assertRaises(SwarmTurnTimeout):
            self.stage().run(_SOLO)


if __name__ == '__main__':
    unittest.main()
