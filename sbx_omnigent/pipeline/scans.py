"""Security scan stages: effort tiers, the plugin, what they may be."""

from __future__ import annotations

from sbx_omnigent import agy, codex
from sbx_omnigent.pipeline.errors import PipelineError
from sbx_omnigent.pipeline.model import (
    PipelineConfig,
    PipelineStage,
    _iter_stages,
)

#: The claude-security plugin's tiers a scan stage may use. ``high`` is
#: the most thorough and the most expensive.
SCAN_EFFORTS = ('low', 'medium', 'high')


#: The Claude Code plugin a scan stage runs; the pipeline's image must
#: install it (``image.claude_plugins``).
SCAN_PLUGIN = 'claude-security'


#: What a scan stage may not also be: it is its own kind of stage. It
#: may set ``on_block``, the writer that fixes what it finds.
_SCAN_EXCLUDES = ('write', 'gate', 'selects', 'verifies', 'checks')


def _validate_scans(config: PipelineConfig) -> None:
    """
    Refuse a ``scans:`` stage that cannot scan what ships.

    :param config: The assembled config, its references already
        checked by :func:`_validate_stage_refs`.
    :raises PipelineError: On a scan combined with another kind's key,
        run by more than one agent or by an agent that is not Claude,
        aimed at a stage that is not a writer or that it does not reach
        through ``needs``, blocking back to a different writer, or in
        a pipeline whose image does not install the plugin.
    """
    stages = _iter_stages(config.stages)
    by_id = {stage.id: stage for stage in stages}
    for stage in stages:
        if stage.scans is None:
            continue
        sid, target = stage.id, stage.scans
        other = [key for key in _SCAN_EXCLUDES if getattr(stage, key)]
        if other:
            raise PipelineError(
                f'stage {sid!r}: scans cannot be combined with '
                f'{", ".join(other)}. A scan is its own kind of stage.'
            )
        if len(stage.run) != 1:
            raise PipelineError(
                f'stage {sid!r}: a scan runs one agent, not '
                f'{len(stage.run)}.'
            )
        agent = config.agents[stage.run[0]]
        if agent.harness in agy.AGY_HARNESSES or (
            agent.harness in codex.CODEX_HARNESSES
        ):
            raise PipelineError(
                f'stage {sid!r}: a scan runs the claude-security plugin, '
                f'so its agent must be a Claude agent, not '
                f'{agent.harness!r}.'
            )
        if not by_id[target].write:
            raise PipelineError(
                f'stage {sid!r} scans {target!r}, which is not a writer. '
                f'It must name the writer whose branch ships.'
            )
        if target not in _upstream(by_id, sid):
            raise PipelineError(
                f'stage {sid!r} scans {target!r} but does not reach it '
                f'through needs, so it could scan before {target!r} has '
                f'written anything. List the review of {target!r} in its '
                f'needs.'
            )
        if stage.on_block not in (None, target):
            raise PipelineError(
                f'stage {sid!r}: on_block must be {target!r}, the writer '
                f'it scans and the one that can fix what it finds.'
            )
        plugins = config.image.claude_plugins if config.image else ()
        if not any(
            p.split('@', 1)[0] == SCAN_PLUGIN for p in plugins
        ):
            raise PipelineError(
                f'stage {sid!r} runs the {SCAN_PLUGIN} plugin, which the '
                f'pipeline image does not install. Add it to the image: '
                f'claude_plugins: [{SCAN_PLUGIN}@claude-plugins-official]'
            )


def _upstream(by_id: dict[str, PipelineStage], sid: str) -> set[str]:
    """Every stage *sid* depends on through ``needs``, transitively."""
    seen: set[str] = set()
    pending = list(by_id[sid].needs)
    while pending:
        current = pending.pop()
        if current in seen or current not in by_id:
            continue
        seen.add(current)
        pending.extend(by_id[current].needs)
    return seen
