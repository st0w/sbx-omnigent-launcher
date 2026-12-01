"""Provision-only runs: every node stood up, and no turn driven.

Run: python -m unittest tests.test_runner_provision
"""

from __future__ import annotations

import threading
import unittest
from unittest import mock

from sbx_omnigent.pipeline.model import PipelineStage
from sbx_omnigent.runner.context import RunContext
from sbx_omnigent.runner.provision import Provisioner

_BUILD = PipelineStage(id='build', run=('coder',), write=True)
_READ = PipelineStage(id='survey', run=('reader',))
_REVIEW = PipelineStage(
    id='review', run=('sec', 'bugs'), needs=('build',), gate='consensus',
)
_JUDGE = PipelineStage(id='pick', run=('judge',), selects=('build',))


class _ProvisionTest(unittest.TestCase):
    def setUp(self) -> None:
        self.wt = mock.Mock()
        self.wt.create_node_worktree.side_effect = (
            lambda run_id, node, **kw: f'/w/{node}'
        )
        self.wt.create_judge_worktree.return_value = '/w/pick'
        self.wt.node_branch.side_effect = (
            lambda run_id, node: f'pl/{run_id}/{node}'
        )
        self.driver = mock.Mock()
        self.driver.create.side_effect = (
            lambda agent, wt, mode, label: f's-{label}'
        )
        self.forfeits = mock.Mock()
        self.forfeits.judge_candidates.return_value = ['build']
        self.disposal = mock.Mock()

    def provision(
        self, *stages: PipelineStage, resume: bool = False
    ) -> Provisioner:
        config = mock.Mock(stages=list(stages))
        self.ctx = RunContext(
            config=config, worktrees=self.wt, sessions=mock.Mock(),
            run_id='r1', nodes={}, stage_by_id={s.id: s for s in stages},
            lock=threading.RLock(), max_rounds=2,
        )
        provisioner = Provisioner(
            self.ctx, driver=self.driver, forfeits=self.forfeits,
            disposal=self.disposal, resume=resume,
        )
        self.result = provisioner.run()
        return provisioner


class TestEachKind(_ProvisionTest):
    def test_a_writer_gets_a_writable_clone_and_its_branch(self) -> None:
        self.provision(_BUILD)
        node = self.ctx.nodes['build']
        self.assertEqual(
            (node.kind, node.branch, node.worktree, node.session),
            ('writer', 'pl/r1/build', '/w/build', 's-build'),
        )
        self.driver.create.assert_called_once_with(
            'coder', '/w/build', 'rw', 'build',
        )

    def test_a_reader_gets_a_read_only_clone_and_no_branch(self) -> None:
        self.provision(_READ)
        self.assertIsNone(self.ctx.nodes['survey'].branch)
        self.driver.create.assert_called_once_with(
            'reader', '/w/survey', 'ro', 'survey',
        )

    def test_each_reviewer_mounts_the_writer_s_clone(self) -> None:
        provisioner = self.provision(_BUILD, _REVIEW)
        self.assertEqual(
            [(b['node'], b['worktree'], b['mode'])
             for b in provisioner.bindings[1:]],
            [('review-sec', '/w/build', 'ro'),
             ('review-bugs', '/w/build', 'ro')],
        )

    def test_a_judge_mounts_its_candidates(self) -> None:
        self.provision(_BUILD, _JUDGE)
        self.wt.create_judge_worktree.assert_called_once_with(
            'r1', 'pick', ['build'], replace=False,
        )
        self.assertEqual(self.ctx.nodes['pick'].session, 's-pick')

    def test_a_judge_with_no_candidates_is_not_stood_up(self) -> None:
        self.forfeits.judge_candidates.return_value = []
        self.provision(_BUILD, _JUDGE)
        self.assertNotIn('pick', self.ctx.nodes)

    def test_a_parallel_stage_stands_up_each_node(self) -> None:
        block = PipelineStage(id='both', parallel=(_BUILD, _READ))
        self.provision(block)
        self.assertEqual(sorted(self.ctx.nodes), ['build', 'survey'])


class TestTheResult(_ProvisionTest):
    def test_it_is_provisioned_with_every_binding(self) -> None:
        self.provision(_BUILD, _REVIEW)
        self.assertEqual(self.result.status, 'provisioned')
        self.assertEqual(
            [b['session'] for b in self.result.bindings],
            ['s-build', 's-review-sec', 's-review-bugs'],
        )

    def test_a_resume_replaces_the_clones(self) -> None:
        self.provision(_BUILD, resume=True)
        self.assertTrue(
            self.wt.create_node_worktree.call_args.kwargs['replace']
        )


class TestAFailure(_ProvisionTest):
    def test_tears_down_what_was_stood_up_and_keeps_the_run(self) -> None:
        self.driver.create.side_effect = RuntimeError('no VM')
        with self.assertRaises(RuntimeError):
            self.provision(_BUILD)
        self.disposal.teardown.assert_called_once_with(preserve_run=True)


if __name__ == '__main__':
    unittest.main()
