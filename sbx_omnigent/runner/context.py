"""What every part of a run shares, fixed for the run's life."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, field

from sbx_omnigent.pipeline.model import PipelineConfig, PipelineStage
from sbx_omnigent.runner.records.results import NodeResult
from sbx_omnigent.sbx_access.vm_reads import LocalReads, VmReads
from sbx_omnigent.swarm_session import SwarmSessionClient
from sbx_omnigent.vm_budget.ledger import Ledger
from sbx_omnigent.worktrees import WorktreeManager


@dataclass(frozen=True)
class RunContext:
    """
    The run's shared, read-mostly state, handed to each collaborator.

    Every field is fixed when the run starts. The two mappings are
    shared, not copied: the runner fills them in place as the run
    advances, and a collaborator reading one sees the current state.

    :param config: The parsed pipeline.
    :param worktrees: Host-side git: clones, branches, run artifacts.
    :param sessions: The client that drives agent sessions.
    :param run_id: The run.
    :param nodes: Each node that has run, by id.
    :param stage_by_id: Every stage that runs, by id, a campaign
        module's stages included once it starts.
    :param lock: Guards what parallel nodes write.
    :param max_rounds: How many times a gate or review may loop back.
    :param vm_budget: The host's VM budget every VM of the run is
        admitted against, or ``None`` for none (a runner built outside
        the command).
    :param free_idle_vms: Frees the writer VMs the run keeps idle for
        a re-drive, when one of its VMs has waited long for room; see
        :mod:`sbx_omnigent.runner.vm_room`.
    :param image: The pipeline image the run's VMs boot, or ``None``
        when the pipeline has none.
    :param vm_reads: How the run reads its agents' VMs: with its own
        sbx, or through the sbx service.
    """

    config: PipelineConfig
    worktrees: WorktreeManager
    sessions: SwarmSessionClient
    run_id: str
    nodes: dict[str, NodeResult]
    stage_by_id: dict[str, PipelineStage]
    lock: threading.RLock
    max_rounds: int
    vm_budget: Ledger | None = None
    free_idle_vms: Callable[[], list[str]] | None = None
    image: str | None = None
    vm_reads: VmReads = field(default_factory=LocalReads)
