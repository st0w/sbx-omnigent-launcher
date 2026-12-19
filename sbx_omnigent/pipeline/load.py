"""Loading a ``pipeline.yaml`` into a validated config."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from pydantic import ValidationError

from sbx_omnigent.pipeline.compose import compose
from sbx_omnigent.pipeline.confine import confine
from sbx_omnigent.pipeline.document import PipelineFile
from sbx_omnigent.pipeline.errors import PipelineError
from sbx_omnigent.pipeline.image_spec import _validate_image
from sbx_omnigent.pipeline.model import PipelineConfig, _sanitize
from sbx_omnigent.pipeline.refusals import refusal
from sbx_omnigent.pipeline.schema import FROM_FILE
from sbx_omnigent.pipeline.stages import _default_stages, _resolve_agent
from sbx_omnigent.pipeline.subtasks import _subtasks_of
from sbx_omnigent.pipeline.validate import _validate
from sbx_omnigent.pipeline.verify_config import _validate_verify_setup


def load_pipeline(
    path: str | Path, *, within: Sequence[Path] = ()
) -> PipelineConfig:
    """
    Parse and validate a ``pipeline.yaml``.

    A file that ``extends:`` a base is merged onto it first (see
    :mod:`sbx_omnigent.pipeline.compose`), and every check runs on the
    merged document.

    :param path: Path to the pipeline file.
    :param within: The folders it may read files from (see
        :mod:`sbx_omnigent.pipeline.confine`); empty for anywhere.
    :returns: The validated :class:`PipelineConfig`.
    :raises PipelineError: When a file is missing or malformed, names
        a file outside *within*, or the merged document is internally
        inconsistent.
    """
    fpath = Path(path).resolve()
    raw, sources = compose(fpath, path)
    return build(raw, fpath, sources, within=within)


def build(
    raw: object,
    fpath: Path,
    sources: tuple[Path, ...],
    *,
    within: Sequence[Path] = (),
) -> PipelineConfig:
    """
    Validate a pipeline document and assemble its config.

    Every check the loader makes runs here, on the whole document: the
    schema, the files it names, and the checks across its parts.

    :param raw: The document, merged when it came from several files.
    :param fpath: The file it is loaded as; relative paths in the
        document resolve against its folder.
    :param sources: The files the document came from, *fpath* first.
    :param within: The folders it may read files from; empty for
        anywhere.
    :returns: The validated :class:`PipelineConfig`.
    :raises PipelineError: When the document is malformed or
        internally inconsistent, or a file it names cannot be read.
    """
    try:
        doc = PipelineFile.model_validate(raw, context=FROM_FILE)
    except ValidationError as exc:
        refused = refusal(exc, raw)
        if len(sources) > 1:
            refused = PipelineError(
                f'{refused}\n(checked after merging {fpath.name} onto '
                f'{", ".join(str(base) for base in sources[1:])})'
            )
        raise refused from exc
    base_dir = fpath.parent
    if within:
        # Before the texts, prompts and skills it names are read.
        confine(doc, sources, base_dir, within)
    agents = {
        name: _resolve_agent(name, entry, base_dir=base_dir)
        for name, entry in doc.agents.items()
    }
    config = PipelineConfig(
        name=_sanitize(doc.name or fpath.stem),
        repo=doc.repo,
        base_branch=doc.base_branch,
        agents=agents,
        stages=doc.stages or _default_stages(agents),
        publish=doc.publish,
        task=_text(doc.task, doc.task_file, base_dir, 'task_file'),
        acceptance=_text(
            doc.acceptance, doc.acceptance_file, base_dir, 'acceptance_file'
        ),
        plan_artifact=doc.plan_artifact,
        context=_text(doc.context, doc.context_file, base_dir, 'context_file'),
        setup=_text(doc.setup, doc.setup_file, base_dir, 'setup_file'),
        generated=doc.generated,
        guarded=doc.guarded,
        test_paths=doc.test_paths,
        prewarm=doc.prewarm,
        egress=doc.egress,
        subtasks=_subtasks_of(doc, base_dir),
        turn_timeout=doc.turn_timeout,
        verify=doc.verify,
        image=doc.image,
        disk=doc.disk,
        source_path=fpath,
    )
    _validate(config)
    _validate_verify_setup(config)
    _validate_image(config)
    return config


def _text(
    inline: str | None, file_name: str | None, base_dir: Path, file_key: str
) -> str | None:
    """
    A top-level text, inline or read from the file its ``*_file`` names.

    Mirrors an agent's ``prompt`` / ``prompt_file`` pair for the
    pipeline-wide texts (``task``, ``acceptance``, ``context``,
    ``setup``): a long brief can live in its own file. The file's text
    is kept as written. :class:`PipelineFile` has already refused a
    pair with both set.

    :param inline: The key's inline text, or ``None``.
    :param file_name: The ``*_file`` path, relative to *base_dir*.
    :param base_dir: Directory the pipeline file lives in.
    :param file_key: e.g. ``'task_file'``, for the error.
    :returns: The text, or ``None`` when neither is set.
    :raises PipelineError: If the file cannot be read.
    """
    if file_name is None:
        return inline
    try:
        return (base_dir / file_name).resolve().read_text(encoding='utf-8')
    except OSError as exc:
        raise PipelineError(
            f'cannot read {file_key} {file_name!r}'
        ) from exc
