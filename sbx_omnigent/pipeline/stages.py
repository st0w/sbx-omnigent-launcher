"""The ``agents:``, ``stages:`` and ``publish:`` blocks, parsed."""

from __future__ import annotations

from pathlib import Path

from sbx_omnigent.pipeline.errors import PipelineError
from sbx_omnigent.pipeline.fields import _opt_str, _require_mapping, _str_tuple
from sbx_omnigent.pipeline.model import (
    PipelineAgent,
    PipelineStage,
    PublishSpec,
)
from sbx_omnigent.pipeline.scans import SCAN_EFFORTS
from sbx_omnigent.pipeline.templates import template_prompt

#: Default harness when neither the agent nor its template names one.
_DEFAULT_HARNESS = 'claude-native'


#: Reviewer roles vote; a planner/judge do not. Only used for defaults.
_DEFAULT_GATE = 'consensus'


def _parse_agent(
    name: str, raw: object, *, base_dir: Path
) -> PipelineAgent:
    """
    Parse one ``agents:`` entry into a :class:`PipelineAgent`.

    :param name: The agent key.
    :param raw: The entry's mapping.
    :param base_dir: Directory the pipeline file lives in (resolves
        ``prompt_file`` / ``skills`` relative paths).
    :returns: The parsed agent (prompt already resolved).
    :raises PipelineError: On a malformed entry or unresolved
        template/prompt/skills.
    """
    entry = _require_mapping(raw, f'agent {name!r}')
    template = _opt_str(entry.get('template'), f'agent {name!r} template')
    inline = _opt_str(entry.get('prompt'), f'agent {name!r} prompt')
    prompt_file = _opt_str(
        entry.get('prompt_file'), f'agent {name!r} prompt_file'
    )
    if prompt_file is not None:
        if inline is not None:
            raise PipelineError(
                f'agent {name!r}: set only one of prompt / prompt_file'
            )
        fpath = (base_dir / prompt_file).resolve()
        try:
            inline = fpath.read_text(encoding='utf-8')
        except OSError as exc:
            raise PipelineError(
                f'agent {name!r}: cannot read prompt_file {prompt_file!r}'
            ) from exc
    if inline is not None:
        prompt = inline
    elif template is not None:
        prompt = template_prompt(template)
    else:
        raise PipelineError(
            f'agent {name!r} needs a template or a prompt/prompt_file'
        )

    harness = (
        _opt_str(entry.get('harness'), f'agent {name!r} harness')
        or _DEFAULT_HARNESS
    )
    skills_dir: Path | None = None
    skills = _opt_str(entry.get('skills'), f'agent {name!r} skills')
    if skills is not None:
        sdir = (base_dir / skills).resolve()
        if not sdir.is_dir():
            raise PipelineError(
                f'agent {name!r}: skills path {skills!r} is not a directory'
            )
        skills_dir = sdir
    return PipelineAgent(
        name=name,
        template=template,
        prompt=prompt,
        harness=harness,
        model=_opt_str(entry.get('model'), f'agent {name!r} model'),
        effort=_opt_str(entry.get('effort'), f'agent {name!r} effort'),
        skills_dir=skills_dir,
    )


def _parse_stage(raw: object, *, index: int) -> PipelineStage:
    """
    Parse one ``stages:`` entry (recursively for ``parallel``).

    :param raw: The stage mapping.
    :param index: Position in the list (for a default id).
    :returns: The parsed stage.
    :raises PipelineError: On a malformed stage.
    """
    entry = _require_mapping(raw, f'stage #{index}')
    sid = _opt_str(entry.get('id'), f'stage #{index} id') or f'stage-{index}'

    if 'parallel' in entry:
        sub_raw = entry.get('parallel')
        if not isinstance(sub_raw, list) or not sub_raw:
            raise PipelineError(
                f'stage {sid!r}: parallel must be a non-empty list'
            )
        subs = tuple(
            _parse_stage(s, index=i) for i, s in enumerate(sub_raw)
        )
        return PipelineStage(id=sid, parallel=subs)

    run = _str_tuple(entry.get('run'))
    if run is None or not run:
        raise PipelineError(
            f'stage {sid!r}: run must be an agent name or list of names'
        )
    if not run:
        raise PipelineError(f'stage {sid!r}: run is empty')

    needs = _str_tuple(entry.get('needs', []))
    if needs is None:
        raise PipelineError(f'stage {sid!r}: needs must be a name or list')
    scans, scan_effort = _parse_scan_keys(entry, sid)
    return PipelineStage(
        id=sid,
        run=run,
        write=bool(entry.get('write', False)),
        tests_only=bool(entry.get('tests_only', False)),
        needs=needs,
        from_branch=_opt_str(entry.get('from'), f'stage {sid!r} from'),
        gate=_opt_str(entry.get('gate'), f'stage {sid!r} gate'),
        on_block=_opt_str(entry.get('on_block'), f'stage {sid!r} on_block'),
        selects=_opt_str(entry.get('selects'), f'stage {sid!r} selects'),
        verifies=_opt_str(
            entry.get('verifies'), f'stage {sid!r} verifies'
        ),
        checks=_opt_str(entry.get('checks'), f'stage {sid!r} checks'),
        scans=scans,
        scan_effort=scan_effort,
    )


def _parse_scan_keys(
    entry: dict[str, object], sid: str
) -> tuple[str | None, str | None]:
    """
    Parse a stage's ``scans`` and ``scan_effort``.

    :param entry: The stage mapping.
    :param sid: The stage id, for errors.
    :returns: ``(scans, scan_effort)``; effort defaults to medium.
    :raises PipelineError: On an unknown tier, or a tier without a scan.
    """
    scans = _opt_str(entry.get('scans'), f'stage {sid!r} scans')
    effort = _opt_str(entry.get('scan_effort'), f'stage {sid!r} scan_effort')
    if effort is not None and scans is None:
        raise PipelineError(
            f'stage {sid!r}: scan_effort is only for a stage that scans:'
        )
    if effort is not None and effort not in SCAN_EFFORTS:
        raise PipelineError(
            f'stage {sid!r}: scan_effort {effort!r} must be one of '
            f'{", ".join(SCAN_EFFORTS)}'
        )
    if scans is not None and effort is None:
        effort = 'medium'
    return scans, effort


def _parse_publish(raw: object) -> PublishSpec:
    """Parse the ``publish:`` value (a string mode or a mapping)."""
    if raw is None:
        return PublishSpec()
    if isinstance(raw, str):
        mode = raw.strip().lower()
        if mode not in ('pr', 'local', 'none'):
            raise PipelineError(f'publish {raw!r} must be pr|local|none')
        return PublishSpec(mode=mode)
    entry = _require_mapping(raw, 'publish')
    mode = (_opt_str(entry.get('mode'), 'publish.mode') or 'pr').lower()
    if mode not in ('pr', 'local', 'none'):
        raise PipelineError(f'publish.mode {mode!r} must be pr|local|none')
    # Stacking based each chunk's PR on the previous chunk's branch.
    # Merging that PR with its branch deleted closed the next one, which
    # cannot be reopened while its base is gone. `false` is what every
    # chunk now does, so an existing config saying so still loads.
    stack = entry.get('stack', False)
    if not isinstance(stack, bool):
        raise PipelineError('publish.stack must be true or false')
    if stack:
        raise PipelineError(
            'publish.stack is no longer supported: every pull request '
            'now targets base_branch. A PR stacked on the previous '
            "chunk's branch was closed when that PR merged with its "
            'branch deleted. Remove the key, or set it to false; each '
            "chunk's PR links a view of its own changes instead."
        )
    return PublishSpec(
        mode=mode, branch=_opt_str(entry.get('branch'), 'publish.branch')
    )


def _default_stages(
    agents: dict[str, PipelineAgent],
) -> tuple[PipelineStage, ...]:
    """
    Synthesize the classic swarm when ``stages:`` is omitted.

    Heuristic: the first agent whose template is a writer kind (coder /
    tdd-writer) or named ``build``/``coder`` is the writer; each
    other agent is a reviewer in one consensus stage that loops back.

    :param agents: Declared agents.
    :returns: ``(build, review)`` stages.
    :raises PipelineError: When no writer can be identified.
    """
    writer_kinds = {'coder', 'tdd-writer'}
    writer = next(
        (
            a.name
            for a in agents.values()
            if a.template in writer_kinds or a.name in ('build', 'coder')
        ),
        None,
    )
    if writer is None:
        raise PipelineError(
            'no stages given and no writer agent found (add a coder '
            'template or an explicit stages: block)'
        )
    reviewers = tuple(n for n in agents if n != writer)
    stages = [PipelineStage(id='build', run=(writer,), write=True)]
    if reviewers:
        stages.append(
            PipelineStage(
                id='review',
                run=reviewers,
                needs=('build',),
                gate=_DEFAULT_GATE,
                on_block='build',
            )
        )
    return tuple(stages)
