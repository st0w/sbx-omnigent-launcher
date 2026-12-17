"""GitHub approval needs the pipeline's planner to run first.

Run: python -m unittest tests.test_plan_github_setup
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import click

from sbx_omnigent.pipeline.load import load_pipeline
from sbx_omnigent.pipeline.model import PipelineConfig
from sbx_omnigent.runner.plan_approval.github_setup import (
    refuse_unplanned_build,
)

_HEAD = """\
name: app
repo: ./proj
task: |
  add parse_ports
agents:
  plan: {template: planner}
  build: {template: coder}
stages:
"""

_PLANNED = """\
  - {id: plan, run: plan}
  - {id: build, run: build, write: true, needs: [plan]}
"""

_UNPLANNED = """\
  - {id: build, run: build, write: true}
"""

_BUILD_FIRST = """\
  - {id: build, run: build, write: true}
  - {id: plan, run: plan, needs: [build]}
"""

_PLANNER_IN_PARALLEL = """\
  - id: start
    parallel:
      - {id: plan, run: plan}
      - {id: build, run: build, write: true}
"""


class TestTheBuildWaitsOnThePlanner(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def pipeline(self, stages: str) -> PipelineConfig:
        path = self.root / 'pipeline.yaml'
        path.write_text(_HEAD + stages, encoding='utf-8')
        return load_pipeline(path)

    def refusal(self, stages: str) -> str:
        with self.assertRaises(click.ClickException) as caught:
            refuse_unplanned_build(1001, self.pipeline(stages))
        return caught.exception.message

    def test_a_planner_that_runs_first_is_taken(self) -> None:
        refuse_unplanned_build(1001, self.pipeline(_PLANNED))

    def test_a_pipeline_with_no_planner_is_refused(self) -> None:
        self.assertIn('no planner', self.refusal(_UNPLANNED))

    def test_a_stage_ahead_of_the_planner_is_refused(self) -> None:
        self.assertIn("'build'", self.refusal(_BUILD_FIRST))

    def test_a_planner_beside_a_writer_is_refused(self) -> None:
        self.assertIn("'start'", self.refusal(_PLANNER_IN_PARALLEL))

    def test_without_an_approver_any_pipeline_is_taken(self) -> None:
        refuse_unplanned_build(None, self.pipeline(_UNPLANNED))


if __name__ == '__main__':
    unittest.main()
