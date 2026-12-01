"""The module list: ``subtasks:``, or a file of module lines."""

from __future__ import annotations

import re
from pathlib import Path

from sbx_omnigent.pipeline.document import PipelineFile
from sbx_omnigent.pipeline.errors import PipelineError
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


def _subtasks_of(doc: PipelineFile, base_dir: Path) -> tuple[Subtask, ...]:
    """
    The human-supplied module list (per-module campaign), if any.

    ``subtasks:`` is an inline list of ``{id, title}`` mappings;
    ``subtask_file:`` points at a file of ``- [<id>] <title>`` lines
    (relative to the pipeline file). Present and non-empty switches the
    runner into per-module mode: it loops the FULL pipeline (plan +
    build) once per module, in order. Ids are cleaned and made unique,
    so they are safe to name branches with.

    :param doc: The validated file.
    :param base_dir: Directory the pipeline file lives in (resolves
        ``subtask_file``).
    :returns: The ordered modules, or ``()`` when neither is set.
    :raises PipelineError: If the file cannot be read or has no items.
    """
    path = doc.subtask_file
    if path is not None:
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
    out: list[Subtask] = []
    seen: set[str] = set()
    for item in doc.subtasks or ():
        clean = _sanitize(item.id)
        base, n = clean, 2
        while clean in seen:
            clean, n = f'{base}-{n}', n + 1
        seen.add(clean)
        out.append(Subtask(id=clean, title=item.title))
    return tuple(out)
