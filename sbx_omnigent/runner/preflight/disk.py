"""
Whether the host has the disk a run will need at its peak.

Beside every other run on the host: each run sets its estimate aside
(see :mod:`sbx_omnigent.vm_budget.disk`), and a run starting later
counts those as taken.
"""

from __future__ import annotations

import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import click

from sbx_omnigent import orphans
from sbx_omnigent.pipeline.model import PipelineConfig, _iter_stages
from sbx_omnigent.runner.stage_kinds import stage_kind, writer_is_terminal
from sbx_omnigent.sbx_access.host_facts import HostFacts
from sbx_omnigent.vm_budget.disk import (
    DiskReservations,
    DiskShort,
    Reservation,
)
from sbx_omnigent.vm_budget.record import BudgetError

#: Bytes per GB, as ``disk:`` counts them.
_GB = 1_000_000_000


def max_concurrent_vms(
    config: PipelineConfig, *, reclaim: bool = True
) -> int:
    """
    How many microVMs one pass through the DAG stands up at once.

    One VM per node, and one per reviewer agent in a review stage.
    Campaign runs loop this same set per chunk and dispose each chunk's
    VMs as it publishes (see
    :meth:`~sbx_omnigent.runner.campaign.Campaign._release_sessions`),
    so a pass is also the campaign's peak — unless ``--keep``
    suppresses that reclaim, which :func:`preflight_disk` accounts
    for.

Only WRITERS now sum. Everything else is freed before the peak:

    - A review stage's VMs go as soon as its votes are in, so two
      review stages are never up together and only the LARGEST one
      counts. ``parallel:`` does not change that — it means isolated
      BRANCHES, not concurrent execution; :meth:`_exec_stage` walks a
      group's children one at a time.
    - A reader, a judge or a contract check is freed the moment its
      stage completes (see
      :meth:`PipelineRunner._release_completed_session`): none is ever
      driven again, so holding one to publish was pure waste.
    - A writer nothing can loop back to is freed the same way (see
      :func:`writer_is_terminal`). Only writers a review gate or the
      verification gate can re-drive keep their VMs to publish.

    :param config: The parsed pipeline.
    :param reclaim: Whether finished VMs are freed (false under
        ``--keep``, where every node of every round accumulates).
    :returns: The peak concurrent VM count.
    """
    total = 0
    reviewers: list[int] = []
    for stage in _iter_stages(config.stages):
        if stage.parallel or not stage.run:
            continue  # a parallel group's children are yielded too
        kind = stage_kind(stage)
        if kind == 'review':
            if reclaim:
                reviewers.append(len(stage.run))
            else:
                total += len(stage.run)
        elif reclaim and (
            kind in ('reader', 'judge', 'check', 'scan')
            or (kind == 'writer' and writer_is_terminal(config, stage.id))
        ):
            continue  # freed at stage completion, never re-driven
        else:
            total += 1
    total += max(reviewers, default=0)
    if config.verify is not None:
        # The pre-publish gate stands up one more sandbox, alongside the
        # chunk's nodes (they are disposed at publish, which is AFTER).
        total += 1
    return total


def writer_worktrees(config: PipelineConfig) -> int:
    """
    How many BUILD worktrees one pass leaves on the host.

    Only writers are counted. Every node that cuts a clone pays for its
    checked-out tree, but a node clone is a LOCAL clone of the run's hub
    (hardlinked objects), so the repo itself is nearly free and the real
    cost is what the agent builds in it — which only a writer does.
    Measured: writer worktrees at 0.7 to 2.5 GB against reader and
    judge worktrees at 140 to 520 KB, four orders apart. A review
    round cuts a source-only snapshot of the branch and removes it
    when the round ends, which is the reader/judge class of cost —
    four orders below a writer's, and transient.

    The verification gate's throwaway clone counts as a writer: it runs
    the project's build and test command from clean.

    :param config: The parsed pipeline.
    :returns: The build-worktree count for one pass.
    """
    total = sum(
        1
        for stage in _iter_stages(config.stages)
        if stage.run and stage_kind(stage) == 'writer'
    )
    if config.verify is not None:
        total += 1
    return total


class _DiskUsage(Protocol):
    """What the check reads from ``shutil.disk_usage``."""

    @property
    def free(self) -> int:
        """:returns: The bytes free."""
        ...


@dataclass(frozen=True)
class DiskNeed:
    """
    What one run will need at its peak, term by term.

    :param vms: MicroVMs up at once.
    :param per_vm: Bytes each costs.
    :param trees: Build worktrees still to be cut.
    :param per_tree: Bytes each costs.
    :param headroom: Bytes left for the host itself.
    :param passes: Modules held at once (several only under --keep).
    """

    vms: int
    per_vm: int
    trees: int
    per_tree: int
    headroom: int
    passes: int

    @property
    def size(self) -> int:
        """:returns: Bytes the run itself uses: no headroom."""
        return self.vms * self.per_vm + self.trees * self.per_tree


def disk_need(
    config: PipelineConfig,
    *,
    keep: bool = False,
    per_vm_bytes: int | None = None,
    per_worktree_bytes: int | None = None,
    floor_bytes: int | None = None,
    worktrees_on_disk: int = 0,
) -> DiskNeed:
    """
    Estimate the disk a run will need at its peak.

    The estimate has TWO terms, because a run occupies the host twice
    over: the microVMs, and the host worktrees they mount. Counting only
    the VMs is what let a run start on ~23 GB and then exhaust the disk
    two modules in — the worktrees were the larger half.

    :param config: The parsed pipeline (sizes both counts).
    :param keep: Whether ``--keep`` is set. It suppresses EVERY
        reclaim — each module's VMs and worktrees, and each review
        round's reviewers — so the estimate both stops collapsing
        reviewers to one stage and multiplies by the module count,
        rather than letting that be discovered at module four. (A
        planner-proposed campaign's chunk count is unknown until it
        runs, so that case is still counted as one pass.)
    :param per_vm_bytes: Disk per microVM; ``None`` takes the
        pipeline's ``disk:`` value.
    :param per_worktree_bytes: Disk per build worktree; ``None`` takes
        the pipeline's ``disk:`` value.
    :param floor_bytes: Headroom to leave the host; ``None`` takes the
        pipeline's ``disk:`` value.
    :param worktrees_on_disk: Writer worktrees a RESUME already has,
        subtracted from the estimate. A resumed run does not re-cut the
        trees it already carries, and demanding their space a second
        time is what refused a resume for roughly twice its honest need.
    :returns: The estimate.
    """
    spec = config.disk
    # --keep holds every module's VMs AND worktrees to the end of the
    # run; without it each module's are reclaimed as it publishes.
    passes = len(config.subtasks) if keep and config.subtasks else 1
    return DiskNeed(
        vms=max_concurrent_vms(config, reclaim=not keep) * passes,
        per_vm=_bytes(spec.per_vm_gb, per_vm_bytes),
        trees=max(0, writer_worktrees(config) * passes - worktrees_on_disk),
        per_tree=_bytes(spec.per_worktree_gb, per_worktree_bytes),
        headroom=_bytes(spec.headroom_gb, floor_bytes),
        passes=passes,
    )


def _bytes(gb: float, given: int | None) -> int:
    """:returns: *given*, or else *gb* (from ``disk:``) in bytes."""
    return int(gb * _GB) if given is None else given


def preflight_disk(
    config: PipelineConfig,
    *,
    keep: bool = False,
    path: Path | None = None,
    usage: Callable[[Path], _DiskUsage] = shutil.disk_usage,
    per_vm_bytes: int | None = None,
    per_worktree_bytes: int | None = None,
    floor_bytes: int | None = None,
    worktrees_on_disk: int = 0,
    reservations: DiskReservations | None = None,
    run: str | None = None,
    check: bool = True,
    host: HostFacts | None = None,
) -> None:
    """
    Refuse to start a run the host has no disk to finish.

    A microVM's disk is thin-provisioned: the guest sees a roomy
    filesystem while the host grows the backing file on demand. When the
    host runs out, the guest's writes fail as I/O errors and ext4
    protects itself by REMOUNTING READ-ONLY mid-run. Nothing reports
    this as a disk problem — the agent simply starts failing to write,
    and the harness surfaces an opaque ``[Errno 30] Read-only file
    system`` on a temp file. Observed live: five of six VMs went
    read-only and the run died without ever naming the cause.

    So check up front, where the message can name it. Free space alone
    is not enough once runs share the host: a run that has just
    started has used little of what it will need. So the run sets its
    estimate aside in *reservations*, and the space every other live
    run set aside counts as taken.

    :param config: The parsed pipeline (sizes both counts).
    :param keep: Whether ``--keep`` is set (see :func:`disk_need`).
    :param path: Filesystem to measure; ``None`` uses the home
        directory, where sbx keeps its per-sandbox images.
    :param usage: ``shutil.disk_usage``-alike (injected in tests).
    :param per_vm_bytes: See :func:`disk_need`.
    :param per_worktree_bytes: See :func:`disk_need`.
    :param floor_bytes: See :func:`disk_need`.
    :param worktrees_on_disk: See :func:`disk_need`.
    :param reservations: The host's disk reservations; ``None`` checks
        this run alone and reserves nothing.
    :param run: The run's id, recorded with its reservation; ``None``
        for the pipeline's name, the runner's default run id.
    :param check: Whether to refuse a run that does not fit. False
        (``--skip-disk-check``) still reserves, so runs started later
        count this one.
    :param host: The host sbx runs on, whose disk is measured where sbx
        keeps its VM images, and asked about leaked ones; ``None``
        measures *path* and asks this user's sbx.
    :raises click.ClickException: If free space, less what other runs
        set aside, is below the estimate, or the reservation cannot be
        made.
    """
    need = disk_need(
        config,
        keep=keep,
        per_vm_bytes=per_vm_bytes,
        per_worktree_bytes=per_worktree_bytes,
        floor_bytes=floor_bytes,
        worktrees_on_disk=worktrees_on_disk,
    )

    def measure() -> int:
        if host is not None:
            return host.free_bytes()
        return usage(path or Path.home()).free

    def leaked() -> str | None:
        return host.leaked() if host is not None else orphans.orphan_advice()

    if reservations is None:
        free = measure() if check else None
        if free is not None and free < need.headroom + need.size:
            raise _refusal(need, free, (), leaked())
        return
    try:
        reservations.reserve(
            need.size,
            pipeline=config.name,
            run=run or config.name,
            free=measure if check else None,
            headroom=need.headroom,
        )
    except DiskShort as short:
        raise _refusal(need, short.free, short.others, leaked()) from None
    except (BudgetError, OSError) as exc:
        raise click.ClickException(
            f'cannot set disk aside for this run: {exc}'
        ) from exc


def _refusal(
    need: DiskNeed,
    free: int,
    others: tuple[Reservation, ...],
    leaked: str | None,
) -> click.ClickException:
    """
    The refusal of a run the host has no disk for, with the numbers.

    :param need: The run's estimate.
    :param free: Bytes free.
    :param others: Other live runs' reservations.
    :param leaked: A sentence naming leaked VM images, or ``None``.
        They are invisible to every reclaim the launcher can do and to
        ``sbx ls`` itself, so a refusal that omits them sends someone
        hunting the wrong things.
    :returns: The refusal.
    """
    needed = need.headroom + need.size
    taken = (
        f', {sum(r.size for r in others) / _GB:.1f} GB of it set aside '
        f'by {len(others)} other run(s) still running: '
        + ', '.join(
            f'{r.pipeline}/{r.run} ({r.size / _GB:.1f} GB)' for r in others
        )
        if others
        else ''
    )
    held = (
        f' — {need.passes} modules held at once, because --keep never '
        f'reclaims them'
        if need.passes > 1
        else ''
    )
    advice = (
        "Drop --keep so each module's VMs and worktrees are reclaimed "
        'as it publishes, free some space, '
        if need.passes > 1
        else 'Free some space, '
    )
    return click.ClickException(
        f'not enough free disk to run this pipeline: {free / _GB:.1f} GB '
        f'free{taken}, about {needed / _GB:.1f} GB needed{held}: '
        f'{need.vms} microVM(s) at ~{need.per_vm / _GB:.1f} GB, '
        f'{need.trees} host worktree(s) at ~{need.per_tree / _GB:.1f} GB '
        f'(a writer builds into its clone), plus '
        f'{need.headroom / _GB:.0f} GB headroom. A microVM disk is thin-'
        f'provisioned, so running the host out mid-run does not fail '
        f'cleanly: the guest filesystem remounts READ-ONLY and the '
        f'agents start failing with opaque I/O errors. {advice}'
        f'{"wait for another run to finish, " if others else ""}tune '
        f'`disk:` in the pipeline if these per-unit estimates do not fit '
        f'your project, or pass --skip-disk-check to override.'
        + (f'\n\n{leaked}' if leaked else '')
    )
