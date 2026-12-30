"""
What a run holds on disk, sampled at each stage boundary.

See :mod:`sbx_omnigent.disk_metrics` for what is measured and where it
is recorded.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import click

from sbx_omnigent import disk_metrics

if TYPE_CHECKING:
    from sbx_omnigent.runner.context import RunContext
    from sbx_omnigent.runner.progress import RunProgress
    from sbx_omnigent.sbx_access.host_facts import HostFacts


class DiskSamples:
    """
    Records a run's disk use when asked, if measuring is on.

    :param ctx: The run's shared context.
    :param host: The host sbx runs on: its free space and the sbx
        snapshot store.
    :param progress: Where the run is; names the module sampled.
    """

    def __init__(
        self, ctx: RunContext, *, host: HostFacts, progress: RunProgress
    ) -> None:
        self._ctx = ctx
        self._host = host
        self._progress = progress

    def sample(self, event: str) -> None:
        """
        Record what this run is holding on disk right now.

        Off unless :data:`sbx_omnigent.disk_metrics.ENABLE_ENV_VAR` is
        set — measuring a 26 GB build tree means walking its inodes, and
        a full cadre has five of them across ~8 boundaries.

        Sampled at every stage boundary rather than once at the end,
        because the preflight predicts a concurrent PEAK and only a time
        series shows one. Records the sbx snapshot store alongside, so
        the same run also answers whether ``per_vm_gb`` is right.

        Never raises, never fails a run: instrumentation that can cost a
        module is worse than no instrumentation.

        :param event: What boundary this is, e.g. ``"chunk-peak"``.
        """
        if not disk_metrics.enabled():
            return
        run_id = self._ctx.run_id
        wt = self._ctx.worktrees
        try:
            records = disk_metrics.sample(
                run_id=run_id,
                event=event,
                run_dir=wt.run_dir(run_id),
                chunk=self._progress.module_id,
                kinds={
                    node: result.kind
                    for node, result in self._ctx.nodes.items()
                },
                store_layers=self._host.store_layers(),
                free=self._host.free_bytes,
            )
            written = disk_metrics.append(wt.metrics_path(run_id), records)
        except Exception:
            # sample() never raises by contract. Guarded anyway:
            # instrumentation must never be what fails a run.
            return
        if written:
            click.echo(
                f'[disk] {event}: recorded {len(records)} measurement(s) '
                f'to {wt.metrics_path(run_id)}.'
            )
