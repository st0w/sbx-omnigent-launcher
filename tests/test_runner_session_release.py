"""Freeing finished microVMs, and the pre-warmed writers left unused.

Run: python -m unittest tests.test_runner_session_release
"""

from __future__ import annotations

import threading
import unittest
from unittest import mock

import click

from sbx_omnigent.pipeline.model import PipelineStage, Subtask
from sbx_omnigent.runner.context import RunContext
from sbx_omnigent.runner.progress import RunProgress
from sbx_omnigent.runner.records.results import NodeResult
from sbx_omnigent.runner.session_registry import SessionRegistry
from sbx_omnigent.runner.session_release import SessionRelease
from sbx_omnigent.swarm_session import SwarmSessionError

_PLAN = PipelineStage(id='plan', run=('planner',))
_BUILD = PipelineStage(id='build', run=('coder',), write=True)


class _ReleaseTest(unittest.TestCase):
    def setUp(self) -> None:
        echo = mock.patch.object(click, 'echo')
        self.echo = echo.start()
        self.addCleanup(echo.stop)
        terminal = mock.patch(
            'sbx_omnigent.runner.session_release.writer_is_terminal',
            return_value=True,
        )
        self.terminal = terminal.start()
        self.addCleanup(terminal.stop)
        self.sessions = mock.Mock()
        self.sessions.read_transcript.return_value = [('user', 'q')]
        self.wt = mock.Mock()
        self.nodes: dict[str, NodeResult] = {}
        self.ctx = RunContext(
            config=mock.Mock(), worktrees=self.wt, sessions=self.sessions,
            run_id='r1', nodes=self.nodes, stage_by_id={},
            lock=threading.RLock(), max_rounds=2,
        )
        self.progress = RunProgress()
        self.registry = SessionRegistry()
        #: (session, what) per free, in order, with the late-write
        #: landing interleaved.
        self.events: list[tuple[str, str]] = []
        self.disposal = mock.Mock()
        self.disposal.free.side_effect = (
            lambda session, why: self.events.append(('free', session))
        )
        self.writer = mock.Mock()
        self.writer.prewarmed = set()
        self.writer.reconcile_late_writes.side_effect = (
            lambda node: self.events.append(('land', node))
        )
        self.idle = mock.Mock()

    def release(self, *, keep: bool = False) -> SessionRelease:
        return SessionRelease(
            self.ctx, progress=self.progress, registry=self.registry,
            disposal=self.disposal, writer=self.writer, idle=self.idle,
            keep=keep,
        )

    def node(self, stage_id: str, kind: str, session: str | None) -> None:
        self.nodes[stage_id] = NodeResult(
            stage_id, kind, worktree='w', session=session
        )


class TestWhatIsFreed(_ReleaseTest):
    def test_each_once_driven_kind_is_freed(self) -> None:
        for kind in ('reader', 'judge', 'verify', 'check'):
            with self.subTest(kind=kind):
                self.events.clear()
                self.node('plan', kind, f's-{kind}')
                self.release().after_stage(_PLAN, kind)
                self.assertEqual(self.events, [('free', f's-{kind}')])

    def test_a_review_keeps_its_sessions(self) -> None:
        self.node('plan', 'review', 's-review')
        self.release().after_stage(_PLAN, 'review')
        self.disposal.free.assert_not_called()

    def test_keep_frees_nothing(self) -> None:
        self.node('plan', 'reader', 's-plan')
        self.release(keep=True).after_stage(_PLAN, 'reader')
        self.disposal.free.assert_not_called()

    def test_a_session_already_released_is_not_freed_again(self) -> None:
        self.node('plan', 'reader', 's-plan')
        self.registry.released.add('s-plan')
        self.release().after_stage(_PLAN, 'reader')
        self.disposal.free.assert_not_called()

    def test_a_stage_with_no_session_frees_nothing(self) -> None:
        self.node('plan', 'reader', None)
        self.release().after_stage(_PLAN, 'reader')
        self.disposal.free.assert_not_called()

    def test_a_stage_that_left_no_node_frees_nothing(self) -> None:
        self.release().after_stage(_PLAN, 'reader')
        self.disposal.free.assert_not_called()


class TestAWriter(_ReleaseTest):
    def test_one_something_can_drive_again_keeps_its_session(self) -> None:
        self.terminal.return_value = False
        self.node('build', 'writer', 's-build')
        self.release().after_stage(_BUILD, 'writer')
        self.assertEqual(self.events, [])

    def test_one_kept_up_may_be_freed_while_idle(self) -> None:
        self.terminal.return_value = False
        self.node('build', 'writer', 's-build')
        self.release().after_stage(_BUILD, 'writer')
        self.idle.keep.assert_called_once_with('build')

    def test_one_freed_now_is_not_kept(self) -> None:
        self.node('build', 'writer', 's-build')
        self.release().after_stage(_BUILD, 'writer')
        self.idle.keep.assert_not_called()

    def test_its_late_work_lands_before_the_vm_goes(self) -> None:
        self.node('build', 'writer', 's-build')
        self.release().after_stage(_BUILD, 'writer')
        self.assertEqual(
            self.events, [('land', 'build'), ('free', 's-build')]
        )

    def test_a_campaign_chunk_is_judged_by_its_pipeline_stage(self) -> None:
        self.progress.active_subtask = Subtask(id='m1', title='ingest')
        stage = PipelineStage(id='m1-build', run=('coder',), write=True)
        self.node('m1-build', 'writer', 's-build')
        self.release().after_stage(stage, 'writer')
        self.assertEqual(self.terminal.call_args.args[1], 'build')


class TestAReadersTranscript(_ReleaseTest):
    def test_it_is_kept_before_the_session_is_freed(self) -> None:
        self.node('plan', 'reader', 's-plan')
        release = self.release()
        release.after_stage(_PLAN, 'reader')
        self.assertEqual(release.reader_turns, {'plan': (('user', 'q'),)})

    def test_an_empty_one_is_said_and_the_vm_still_freed(self) -> None:
        self.sessions.read_transcript.return_value = []
        self.node('plan', 'reader', 's-plan')
        release = self.release()
        release.after_stage(_PLAN, 'reader')
        self.assertEqual(release.reader_turns, {})
        self.assertIn('EMPTY', self.echo.call_args.args[0])
        self.assertEqual(self.events, [('free', 's-plan')])

    def test_an_unreadable_one_counts_as_empty(self) -> None:
        self.sessions.read_transcript.side_effect = SwarmSessionError('x')
        self.node('plan', 'reader', 's-plan')
        release = self.release()
        release.after_stage(_PLAN, 'reader')
        self.assertEqual(release.reader_turns, {})
        self.assertEqual(self.events, [('free', 's-plan')])

    def test_a_judge_s_is_not_read(self) -> None:
        self.node('plan', 'judge', 's-judge')
        self.release().after_stage(_PLAN, 'judge')
        self.sessions.read_transcript.assert_not_called()


class TestPrewarmedWriters(_ReleaseTest):
    def setUp(self) -> None:
        super().setUp()
        self.writer.prewarmed = {'impl-b', 'impl-a'}
        self.node('impl-a', 'writer', 's-a')
        self.node('impl-b', 'writer', 's-b')

    def test_each_vm_is_freed_and_forgotten(self) -> None:
        self.release().dispose_prewarmed()
        self.assertEqual(self.events, [('free', 's-a'), ('free', 's-b')])
        self.assertEqual(self.nodes, {})
        self.assertEqual(self.writer.prewarmed, set())

    def test_their_clones_are_removed(self) -> None:
        self.release().dispose_prewarmed()
        self.wt.dispose_node_worktrees.assert_called_once_with(
            'r1', ['impl-a', 'impl-b']
        )

    def test_keep_leaves_the_clones(self) -> None:
        self.release(keep=True).dispose_prewarmed()
        self.wt.dispose_node_worktrees.assert_not_called()

    def test_none_prewarmed_removes_nothing(self) -> None:
        self.writer.prewarmed = set()
        self.release().dispose_prewarmed()
        self.wt.dispose_node_worktrees.assert_not_called()

    def test_a_failed_removal_never_fails_the_run(self) -> None:
        self.wt.dispose_node_worktrees.side_effect = click.ClickException(
            'busy'
        )
        self.release().dispose_prewarmed()
        self.assertEqual(self.writer.prewarmed, set())


if __name__ == '__main__':
    unittest.main()
