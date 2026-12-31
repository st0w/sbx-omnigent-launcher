"""How many microVMs the disk preflight expects one pass to hold.

The estimate models what the runner does, so every case here states the
peak the runner actually reaches. Writers a gate can loop back to are
held for the whole pass; everything else is up only while its own
top-level stage runs, and every node of a ``parallel:`` block runs at
the same time as its siblings.

Run: python -m unittest tests.test_disk_peak
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from sbx_omnigent.pipeline.load import load_pipeline
from sbx_omnigent.pipeline.model import PipelineConfig
from sbx_omnigent.runner.preflight.vm_peak import max_concurrent_vms
from tests.support.host import isolate_from_host

#: A reader, then a writer, then a one-reviewer gate on it.
_LINEAR = """\
name: demo
repo: ./proj
publish: local
task: |
  add parse_ports
agents:
  plan: {template: planner, model: claude-sonnet-5}
  build: {template: coder, model: claude-sonnet-5}
  sec: {template: security-reviewer, model: claude-sonnet-5}
stages:
  - {id: plan, run: plan}
  - {id: build, run: build, write: true, needs: [plan]}
  - id: review
    run: [sec]
    needs: [build]
    gate: consensus
    on_block: build
"""

#: Two competing writers and a judge that publishes its pick.
_COMPETE = """\
name: race
repo: ./proj
publish:
  branch: pick
task: |
  implement it
agents:
  ca: {template: coder, model: claude-sonnet-5}
  cb: {template: coder, model: claude-sonnet-5}
  jg: {template: judge, model: claude-sonnet-5}
stages:
  - id: impl
    parallel:
      - {id: impl-a, run: ca, write: true}
      - {id: impl-b, run: cb, write: true}
  - id: pick
    run: jg
    needs: [impl-a, impl-b]
    selects: branch
"""

#: The head every inline pipeline below shares.
_HEAD = (
    'name: p\nrepo: ./proj\npublish: none\ntask: |\n  go\n'
    'agents:\n'
    '  a: {template: coder, model: claude-sonnet-5}\n'
    '  b: {template: coder, model: claude-sonnet-5}\n'
    '  ref: {template: refactoring, model: claude-sonnet-5}\n'
    '  look: {template: planner, model: claude-sonnet-5}\n'
    '  sec: {template: security-reviewer, model: claude-sonnet-5}\n'
    '  bugs: {template: bug-reviewer, model: claude-sonnet-5}\n'
    'stages:\n'
)

#: Two isolated writers, each with its own two-reviewer gate, and a
#: third on the refactor: the shape the live cadre uses.
_THREE_GATES = _HEAD + (
    '  - id: impl\n'
    '    parallel:\n'
    '      - {id: a, run: a, write: true}\n'
    '      - {id: b, run: b, write: true}\n'
    '  - id: rev-a\n    run: [sec, bugs]\n    needs: [a]\n'
    '    gate: consensus\n    on_block: a\n'
    '  - id: rev-b\n    run: [sec, bugs]\n    needs: [b]\n'
    '    gate: consensus\n    on_block: b\n'
    '  - {id: ref, run: ref, write: true, from: a, needs: [rev-a]}\n'
    '  - id: rev-r\n    run: [sec, bugs]\n    needs: [ref]\n'
    '    gate: consensus\n    on_block: ref\n'
)

#: One writer, then both of its two-reviewer gates in one block.
_PARALLEL_GATES = _HEAD + (
    '  - {id: a, run: a, write: true}\n'
    '  - id: gates\n'
    '    parallel:\n'
    '      - id: g1\n        run: [sec, bugs]\n'
    '        needs: [a]\n        gate: consensus\n'
    '        on_block: a\n'
    '      - id: g2\n        run: [sec, bugs]\n'
    '        needs: [a]\n        gate: consensus\n'
    '        on_block: a\n'
)


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        isolate_from_host(self, self.root)

    def _cfg(self, text: str) -> PipelineConfig:
        path = self.root / 'pipeline.yaml'
        path.write_text(text, encoding='utf-8')
        return load_pipeline(path)


class ReclaimedPeakTest(_Base):
    """Finished nodes are freed: one stage's worth is short-lived."""

    def test_a_reader_and_a_later_review_are_never_up_together(
        self,
    ) -> None:
        # build is held for the fix turn; plan and the reviewer each
        # come and go inside their own stage: build + one of them.
        self.assertEqual(max_concurrent_vms(self._cfg(_LINEAR)), 2)

    def test_a_consensus_gate_costs_one_vm_per_reviewer(self) -> None:
        # Its reviewers run side by side: a + (sec, bugs).
        cfg = self._cfg(_HEAD + (
            '  - {id: a, run: a, write: true}\n'
            '  - id: rev\n    run: [sec, bugs]\n    needs: [a]\n'
            '    gate: consensus\n    on_block: a\n'
        ))
        self.assertEqual(max_concurrent_vms(cfg), 3)

    def test_gates_in_separate_stages_count_only_the_largest(
        self,
    ) -> None:
        # Top-level stages run one after another, and a gate's
        # reviewers are freed once their votes are in: 3 writers + 2
        # reviewers, not 3 + 6. Summing them demanded 14 GB of disk
        # that never got used, which refused runs that fit.
        self.assertEqual(max_concurrent_vms(self._cfg(_THREE_GATES)), 5)

    def test_gates_in_one_parallel_block_sum(self) -> None:
        # The children of a `parallel:` block run at the same time, so
        # both gates' reviewers are up together: a + 4. This counted
        # a + 2 until 2026-12-30, from when a block's children ran
        # one at a time.
        self.assertEqual(
            max_concurrent_vms(self._cfg(_PARALLEL_GATES)), 5
        )

    def test_a_running_judge_sits_beside_the_writers_it_judges(
        self,
    ) -> None:
        # Both candidates are held while the judge picks between them,
        # so the judge's own VM is part of the peak; it is freed when
        # it finishes, and never counts twice: impl-a + impl-b + pick.
        self.assertEqual(max_concurrent_vms(self._cfg(_COMPETE)), 3)

    def test_readers_in_one_parallel_block_sum(self) -> None:
        # Two readers running together beside a held writer: a + 2.
        cfg = self._cfg(_HEAD + (
            '  - {id: a, run: a, write: true}\n'
            '  - id: looks\n'
            '    parallel:\n'
            '      - {id: l1, run: look, needs: [a]}\n'
            '      - {id: l2, run: look, needs: [a]}\n'
        ))
        self.assertEqual(max_concurrent_vms(cfg), 3)

    def test_parallel_writers_count_once_each(self) -> None:
        # A block is counted by its CHILDREN, never also as itself.
        cfg = self._cfg(_HEAD + (
            '  - id: impl\n'
            '    parallel:\n'
            '      - {id: a, run: a, write: true}\n'
            '      - {id: b, run: b, write: true}\n'
        ))
        self.assertEqual(max_concurrent_vms(cfg), 2)


class KeptPeakTest(_Base):
    """Under ``--keep`` nothing is freed, so every VM accumulates."""

    def test_keep_counts_the_reader_too(self) -> None:
        self.assertEqual(
            max_concurrent_vms(self._cfg(_LINEAR), reclaim=False), 3
        )

    def test_keep_counts_the_judge_once(self) -> None:
        self.assertEqual(
            max_concurrent_vms(self._cfg(_COMPETE), reclaim=False), 3
        )

    def test_keep_sums_every_gate(self) -> None:
        self.assertEqual(
            max_concurrent_vms(self._cfg(_THREE_GATES), reclaim=False),
            9,
        )

    def test_keep_sums_a_parallel_block_of_gates(self) -> None:
        self.assertEqual(
            max_concurrent_vms(self._cfg(_PARALLEL_GATES), reclaim=False),
            5,
        )


if __name__ == '__main__':
    unittest.main()
