"""Loading a ``pipeline.yaml`` into a validated config."""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import ValidationError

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
from sbx_omnigent.pipeline.yaml_io import _DuplicateKey, _StrictLoader


def load_pipeline(path: str | Path) -> PipelineConfig:
    """
    Parse and validate a ``pipeline.yaml``.

    :param path: Path to the pipeline file.
    :returns: The validated :class:`PipelineConfig`.
    :raises PipelineError: When the file is missing, malformed, or
        internally inconsistent.
    """
    fpath = Path(path).resolve()
    raw = _read(fpath, path)
    try:
        doc = PipelineFile.model_validate(raw, context=FROM_FILE)
    except ValidationError as exc:
        raise refusal(exc, raw) from exc
    base_dir = fpath.parent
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


def _read(fpath: Path, path: str | Path) -> object:
    """
    Read and parse the pipeline file's YAML.

    :param fpath: The file, resolved.
    :param path: The path as the caller gave it, for messages.
    :returns: The parsed YAML, not yet validated.
    :raises PipelineError: When the file cannot be read, is not YAML,
        or defines a key twice.
    """
    try:
        raw_text = fpath.read_text(encoding='utf-8')
    except OSError as exc:
        raise PipelineError(f'cannot read pipeline file {path!r}') from exc
    try:
        return yaml.load(raw_text, _StrictLoader)
    except _DuplicateKey as exc:
        # Worth its own message: this IS valid YAML, which is exactly
        # the problem — the file parses and means something other than
        # what it appears to.
        raise PipelineError(
            f'{fpath.name}: duplicate key {exc.key!r}\n'
            f'  first defined on line {exc.first.line + 1}, '
            f'column {exc.first.column + 1}\n'
            f'  redefined on line {exc.again.line + 1}, '
            f'column {exc.again.column + 1}\n'
            f'YAML keeps the LAST definition and discards the first '
            f'silently, so this file does not mean what it looks like '
            f'it means. Delete one of them.'
        ) from exc
    except yaml.YAMLError as exc:
        raise PipelineError(f'invalid YAML in {path!r}: {exc}') from exc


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
