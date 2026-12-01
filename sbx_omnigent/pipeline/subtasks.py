"""The module list: ``subtasks:``, or a file of module lines."""

from __future__ import annotations

import re
from pathlib import Path

from sbx_omnigent.pipeline.errors import PipelineError
from sbx_omnigent.pipeline.fields import _opt_str, _require_mapping
from sbx_omnigent.pipeline.model import _NAME_SANITIZE_RE, Subtask, _sanitize

#: One ``- [<id>] <title>`` subtask/module line (a ``1. [<id>] …``
#: numbered variant is accepted). Shared by the runner's planner-output
#: parser and the config ``subtask_file`` reader.
_SUBTASK_ITEM_RE = re.compile(
    r'^[ \t]*(?:[-*]|\d+[.)])[ \t]*\[(?P<id>[^\]]+)\]'
    r'[ \t]*(?P<title>.*?)[ \t]*$'
)


def parse_subtask_items(text: str) -> list[Subtask]:
    """
    Parse ``- [<id>] <title>`` lines into ordered, unique subtasks.

    Every matching item line becomes a :class:`Subtask`; non-item lines
    are ignored (no header, no stop-at-prose — the caller pre-slices
    when those semantics are needed). Ids are lowercased to
    ``[a-z0-9-]`` and de-duplicated so they are safe to namespace
    branches with; an id that sanitizes to empty falls back to its
    0-based position.

    :param text: Text containing zero or more item lines.
    :returns: The ordered, de-duplicated subtasks.
    """
    out: list[Subtask] = []
    seen: set[str] = set()
    for line in text.splitlines():
        item = _SUBTASK_ITEM_RE.match(line)
        if item is None:
            continue
        raw_id = item.group('id').strip()
        sid = _NAME_SANITIZE_RE.sub('-', raw_id.lower()).strip('-')
        sid = sid or f's{len(out)}'
        base, n = sid, 2
        while sid in seen:
            sid, n = f'{base}-{n}', n + 1
        seen.add(sid)
        title = (item.group('title') or raw_id).strip()
        out.append(Subtask(id=sid, title=title))
    return out


def _parse_subtasks_config(
    root: dict[str, object], base_dir: Path
) -> tuple[Subtask, ...]:
    """
    Parse the optional human-supplied module list (per-module campaign).

    ``subtasks:`` is an inline list of ``{id, title}`` mappings;
    ``subtask_file:`` points at a file of ``- [<id>] <title>`` lines
    (relative to the pipeline file). At most one may be set. Present
    and non-empty switches the runner into per-module mode: it loops
    the FULL pipeline (plan + build) once per module, in order.

    :param root: The parsed pipeline mapping.
    :param base_dir: Directory the pipeline file lives in (resolves
        ``subtask_file``).
    :returns: The ordered modules, or ``()`` when neither is set.
    :raises PipelineError: If both are set, the file cannot be read, an
        inline entry is malformed, or the result is empty.
    """
    inline = root.get('subtasks')
    path = _opt_str(root.get('subtask_file'), 'subtask_file')
    if path is not None:
        if inline is not None:
            raise PipelineError('set only one of subtasks / subtask_file')
        fpath = (base_dir / path).resolve()
        try:
            text = fpath.read_text(encoding='utf-8')
        except OSError as exc:
            raise PipelineError(
                f'cannot read subtask_file {path!r}'
            ) from exc
        items = parse_subtask_items(text)
        if not items:
            raise PipelineError(
                f'subtask_file {path!r} has no "- [<id>] <title>" items'
            )
        return tuple(items)
    if inline is None:
        return ()
    if not isinstance(inline, list) or not inline:
        raise PipelineError('subtasks must be a non-empty list')
    out: list[Subtask] = []
    seen: set[str] = set()
    for i, entry in enumerate(inline):
        item = _require_mapping(entry, f'subtasks[{i}]')
        sid = _opt_str(item.get('id'), f'subtasks[{i}].id')
        title = _opt_str(item.get('title'), f'subtasks[{i}].title')
        if sid is None or title is None:
            raise PipelineError(f'subtasks[{i}] needs id and title')
        clean = _sanitize(sid)
        base, n = clean, 2
        while clean in seen:
            clean, n = f'{base}-{n}', n + 1
        seen.add(clean)
        out.append(Subtask(id=clean, title=title))
    return tuple(out)
