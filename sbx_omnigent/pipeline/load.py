"""Loading a ``pipeline.yaml`` into a validated config."""

from __future__ import annotations

from pathlib import Path

import yaml

from sbx_omnigent.pipeline.errors import PipelineError
from sbx_omnigent.pipeline.fields import (
    _opt_str,
    _parse_disk,
    _parse_egress,
    _parse_generated,
    _parse_globs,
    _parse_plan_artifact,
    _parse_prewarm,
    _parse_turn_timeout,
    _refuse_build_cache,
    _require_mapping,
    _resolve_text_or_file,
)
from sbx_omnigent.pipeline.image_spec import _parse_image, _validate_image
from sbx_omnigent.pipeline.model import PipelineConfig, _sanitize
from sbx_omnigent.pipeline.stages import (
    _default_stages,
    _parse_agent,
    _parse_publish,
    _parse_stage,
)
from sbx_omnigent.pipeline.subtasks import _parse_subtasks_config
from sbx_omnigent.pipeline.validate import _validate
from sbx_omnigent.pipeline.verify_config import (
    _parse_verify,
    _validate_verify_setup,
)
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
    try:
        raw_text = fpath.read_text(encoding='utf-8')
    except OSError as exc:
        raise PipelineError(f'cannot read pipeline file {path!r}') from exc
    try:
        raw = yaml.load(raw_text, _StrictLoader)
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
    root = _require_mapping(raw, 'pipeline')

    repo = _opt_str(root.get('repo'), 'repo')
    if repo is None:
        raise PipelineError('pipeline: repo is required')

    agents_raw = _require_mapping(root.get('agents'), 'agents')
    if not agents_raw:
        raise PipelineError('pipeline: at least one agent is required')
    base_dir = fpath.parent
    agents = {
        name: _parse_agent(name, entry, base_dir=base_dir)
        for name, entry in agents_raw.items()
    }

    stages_raw = root.get('stages')
    if stages_raw is None:
        stages = _default_stages(agents)
    else:
        if not isinstance(stages_raw, list) or not stages_raw:
            raise PipelineError('stages must be a non-empty list')
        stages = tuple(
            _parse_stage(s, index=i) for i, s in enumerate(stages_raw)
        )

    _refuse_build_cache(root)
    name = _opt_str(root.get('name'), 'name') or _sanitize(fpath.stem)
    config = PipelineConfig(
        name=_sanitize(name),
        repo=repo,
        base_branch=_opt_str(root.get('base_branch'), 'base_branch'),
        agents=agents,
        stages=stages,
        publish=_parse_publish(root.get('publish')),
        task=_resolve_text_or_file(root, base_dir, 'task'),
        acceptance=_resolve_text_or_file(root, base_dir, 'acceptance'),
        plan_artifact=_parse_plan_artifact(root.get('plan_artifact')),
        context=_resolve_text_or_file(root, base_dir, 'context'),
        setup=_resolve_text_or_file(root, base_dir, 'setup'),
        generated=_parse_generated(root.get('generated')),
        guarded=_parse_globs(root.get('guarded'), 'guarded'),
        test_paths=_parse_globs(root.get('test_paths'), 'test_paths'),
        prewarm=_parse_prewarm(root.get('prewarm')),
        egress=_parse_egress(root.get('egress')),
        subtasks=_parse_subtasks_config(root, base_dir),
        turn_timeout=_parse_turn_timeout(root.get('turn_timeout')),
        verify=_parse_verify(root.get('verify')),
        image=_parse_image(root.get('image')),
        disk=_parse_disk(root.get('disk')),
        source_path=fpath,
    )
    _validate(config)
    _validate_verify_setup(config)
    _validate_image(config)
    return config
