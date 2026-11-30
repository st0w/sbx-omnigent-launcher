"""Where a run's lasting records live: under the canonical root.

Two records outlive their run: the bundles of implementations a judge
did not choose, and the disk measurements. Both sit under the canonical
root, never the worktree root. Everything the launcher deletes goes
through ``WorktreeManager._remove_under_root``, which refuses anything
outside ``worktree_root``, so no teardown can sweep them. A completed
run also deletes its own run folder, so a record kept there would
survive only the runs that failed. That bias is what made the planning
session's record useless.

Each record is filed under its pipeline's name. Run ids are short names
the operator picks, and two pipelines can each have a run of the same
id. Filed by run id alone, the second pipeline's bundle of a node with
the same name overwrote the first's, and their measurements mixed in one
file. Without a pipeline (a swarm, or a caller that names none) records
keep the layout from before.

Names reach here already validated by
:class:`~sbx_omnigent.worktrees.WorktreeManager`, which owns the rule.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

#: The directory under the canonical root that holds the bundles of
#: implementations a judge did not choose. A run id may legally contain
#: ``_``, so a run called ``_retained`` would have collided with this
#: directory had it lived under the worktree root.
RETAINED_DIR = '_retained'

#: The directory under the canonical root that holds disk measurements.
METRICS_DIR = '_metrics'


@dataclass(frozen=True)
class RecordPaths:
    """
    The paths of one manager's lasting records.

    :param canonical_root: Host dir holding the bare mirrors.
    :param pipeline: The pipeline the records belong to, already
        validated; ``None`` files them directly under each record
        directory, as before records were kept per pipeline.
    """

    canonical_root: str
    pipeline: str | None = None

    def _under(self, directory: str) -> str:
        """
        :param directory: A record directory, e.g. :data:`METRICS_DIR`.
        :returns: That directory, under the pipeline's name if any.
        """
        base = os.path.join(self.canonical_root, directory)
        return base if self.pipeline is None else (
            os.path.join(base, self.pipeline)
        )

    def metrics(self, run_id: str) -> str:
        """
        :param run_id: Pipeline run id, already validated.
        :returns: The run's JSONL metrics file.
        """
        return os.path.join(self._under(METRICS_DIR), f'{run_id}.jsonl')

    def retained_root(self) -> str:
        """:returns: The directory holding retained losing branches."""
        return self._under(RETAINED_DIR)

    def retained_bundle(self, run_id: str, node_id: str) -> str:
        """
        :param run_id: Pipeline run id, already validated.
        :param node_id: The node whose branch is retained, already
            validated.
        :returns: Where that node's bundle lives.
        """
        return os.path.join(
            self.retained_root(), run_id, f'{node_id}.bundle'
        )
