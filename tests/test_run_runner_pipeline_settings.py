"""
``scripts/run-runner.sh``: where the pipeline comes from, and how its
plan is approved.

Run from the repository root.
"""

from __future__ import annotations

import unittest

from tests.support.run_runner import ScriptTest


class TestThePipelineFromTheRepo(ScriptTest):
    def test_its_path_is_passed_in_place_of_a_file(self) -> None:
        for unset in (None, ''):
            with self.subTest(OMNI_PIPELINE=unset):
                result = self.run_script(
                    '--run-id', 'demo-1', OMNI_PIPELINE=unset,
                    OMNI_PIPELINE_IN_REPO='omnigent/pipeline.yaml',
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                argv = self.runner_argv()
                self.assertEqual(
                    argv[argv.index('--pipeline-in-repo') + 1],
                    'omnigent/pipeline.yaml',
                )
                self.assertNotIn('-c', argv)

    def test_a_resume_names_its_run(self) -> None:
        result = self.run_script(
            '--run-id', 'demo-1', '--resume', OMNI_PIPELINE=None,
            OMNI_PIPELINE_IN_REPO='omnigent/pipeline.yaml',
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            self.runner_argv()[-3:], ['--run-id', 'demo-1', '--resume']
        )

    def test_without_it_a_file_is_passed(self) -> None:
        result = self.run_script(
            '--run-id', 'demo-1', OMNI_PIPELINE_IN_REPO=''
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('--pipeline-in-repo', self.runner_argv())

    def test_both_are_refused(self) -> None:
        result = self.run_script(
            '--run-id', 'demo-1',
            OMNI_PIPELINE_IN_REPO='omnigent/pipeline.yaml',
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn('not both', result.stderr)
        self.assertFalse(self.argv_file.exists())

    def test_neither_is_refused(self) -> None:
        for value in (None, ''):
            with self.subTest(value=value):
                result = self.run_script(
                    '--run-id', 'demo-1', OMNI_PIPELINE=value,
                    OMNI_PIPELINE_IN_REPO=value,
                )
                self.assertEqual(result.returncode, 2)
                self.assertIn('OMNI_PIPELINE_IN_REPO', result.stderr)
                self.assertFalse(self.argv_file.exists())

    def test_a_relative_file_is_refused(self) -> None:
        result = self.run_script(
            '--run-id', 'demo-1', OMNI_PIPELINE='omnigent/pipeline.yaml'
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn('OMNI_PIPELINE must be an absolute', result.stderr)
        self.assertFalse(self.argv_file.exists())


class TestThePlanApproval(ScriptTest):
    def test_unset_the_runner_chooses(self) -> None:
        for value in (None, ''):
            with self.subTest(value=value):
                result = self.run_script(
                    '--run-id', 'demo-1', OMNI_PLAN_APPROVAL=value,
                    OMNI_PLAN_APPROVER=value,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                argv = self.runner_argv()
                self.assertNotIn('--plan-approval', argv)
                self.assertNotIn('--plan-approver', argv)

    def test_the_mode_and_approver_are_passed_on(self) -> None:
        result = self.run_script(
            '--run-id', 'demo-1', OMNI_PLAN_APPROVAL='github',
            OMNI_PLAN_APPROVER='12345',
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        argv = self.runner_argv()
        self.assertEqual(argv[argv.index('--plan-approval') + 1], 'github')
        self.assertEqual(argv[argv.index('--plan-approver') + 1], '12345')
        self.assertEqual(argv[-2:], ['--run-id', 'demo-1'])

    def test_each_is_passed_on_its_own_for_the_runner_to_judge(
        self,
    ) -> None:
        for name, flag in (
            ('OMNI_PLAN_APPROVAL', '--plan-approval'),
            ('OMNI_PLAN_APPROVER', '--plan-approver'),
        ):
            with self.subTest(name=name):
                result = self.run_script('--run-id', 'demo-1', **{name: '1'})
                self.assertEqual(result.returncode, 0, result.stderr)
                argv = self.runner_argv()
                self.assertEqual(argv[argv.index(flag) + 1], '1')


if __name__ == '__main__':
    unittest.main()
