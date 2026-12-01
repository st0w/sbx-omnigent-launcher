"""The agents a pipeline declares, and the stages it runs by default."""

from __future__ import annotations

from pathlib import Path

from sbx_omnigent.pipeline.document import AgentEntry
from sbx_omnigent.pipeline.errors import PipelineError
from sbx_omnigent.pipeline.model import PipelineAgent, PipelineStage
from sbx_omnigent.pipeline.templates import template_prompt

#: Default harness when neither the agent nor its template names one.
_DEFAULT_HARNESS = 'claude-native'


#: Reviewer roles vote; a planner/judge do not. Only used for defaults.
_DEFAULT_GATE = 'consensus'


def _resolve_agent(
    name: str, entry: AgentEntry, *, base_dir: Path
) -> PipelineAgent:
    """
    Turn one validated ``agents:`` entry into a :class:`PipelineAgent`.

    :param name: The agent key.
    :param entry: The entry, as the file wrote it.
    :param base_dir: Directory the pipeline file lives in (resolves
        ``prompt_file`` / ``skills`` relative paths).
    :returns: The agent, its prompt read.
    :raises PipelineError: When both ``prompt`` and ``prompt_file`` are
        set, a file cannot be read, a template is unknown, or neither a
        template nor a prompt is given.
    """
    template = entry.template
    inline = entry.prompt
    prompt_file = entry.prompt_file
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

    harness = entry.harness or _DEFAULT_HARNESS
    skills_dir: Path | None = None
    skills = entry.skills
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
        model=entry.model,
        effort=entry.effort,
        skills_dir=skills_dir,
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
