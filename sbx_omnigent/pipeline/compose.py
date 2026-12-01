"""
One pipeline document from a project file and the base it extends.

A project file may name a base with ``extends:``, so the agents, stages
and image that several projects share live in one file. Each file holds
only its tier's settings (:mod:`sbx_omnigent.pipeline.tiers`), checked
before the merge. The base is read first and the project file merged
onto it: a mapping merges key by key, anything else (a list, a string,
a number) replaces what the base said, and a key set to null leaves the
base's value standing. A base may extend another base.

A relative path in a file resolves against that file's own folder. The
loader resolves paths against the project file's folder, so a base's
paths are made absolute before the merge. Every check of the pipeline
itself runs on the merged document, never on one file alone.
"""

from __future__ import annotations

from pathlib import Path

import yaml

from sbx_omnigent.pipeline import tiers
from sbx_omnigent.pipeline.errors import PipelineError
from sbx_omnigent.pipeline.yaml_io import _DuplicateKey, _StrictLoader

#: Keys of an ``agents:`` entry that name a path relative to the file.
_AGENT_FILE_KEYS = ('prompt_file', 'skills')


def compose(
    fpath: Path, shown: str | Path
) -> tuple[object, tuple[Path, ...]]:
    """
    Read a pipeline file and every base it extends, merged into one.

    A file that extends nothing is returned as read. Otherwise the
    project file and each base are held to their tiers first.

    :param fpath: The project file, resolved.
    :param shown: Its path as the caller gave it, for messages.
    :returns: The merged document, not yet validated, and the files it
        came from, the project file first.
    :raises PipelineError: When a file cannot be read or is not YAML,
        ``extends:`` is not a path, a base is not a mapping, a file
        sets what its tier may not, or the files extend each other in
        a circle.
    """
    raw = read(fpath, shown)
    if not isinstance(raw, dict) or raw.get('extends') is None:
        return raw, (fpath,)
    project = _written_out(raw)
    tiers.check(project, tiers.PROJECT, shown)
    merged = dict(project)
    sources = [fpath]
    while merged.get('extends') is not None:
        base_path = _base_path(merged.pop('extends'), sources[-1])
        if base_path in sources:
            raise PipelineError(
                f'{sources[-1].name} extends {base_path}, which is already '
                f'one of its bases: the files extend each other in a circle'
            )
        base = read(base_path, base_path)
        if not isinstance(base, dict):
            raise PipelineError(
                f'{base_path} is the base of {sources[-1].name}, and must '
                f'be a mapping'
            )
        base = _written_out(base)
        tiers.check(base, tiers.BASE, base_path)
        # The base's own `extends:` is followed next, its path read
        # against the base's folder.
        merged = _merge(_anchored(base, base_path.parent), merged)
        sources.append(base_path)
    merged.pop('extends', None)
    return _publish_off_unless_asked(merged, project), tuple(sources)


def _written_out(doc: dict) -> dict:
    """
    *doc* with its ``publish:`` shorthand written out as a mapping.

    ``publish: pr`` becomes ``publish: {mode: pr}``. ``publish:`` is
    split between the tiers: the base names the branch, the project
    the mode. Written out, a project's mode merges with the base's
    branch instead of replacing it, and a base that sets a mode this
    way is refused like one that writes ``mode:``.

    :param doc: One file's document.
    :returns: A new document.
    """
    publish = doc.get('publish')
    if isinstance(publish, str):
        return {**doc, 'publish': {'mode': publish}}
    return dict(doc)


def _publish_off_unless_asked(merged: dict, project: dict) -> dict:
    """
    Publish nothing unless the project file asks to.

    A ``publish:`` mapping with no mode publishes a pull request. A
    base may only name the branch, so a project that says nothing about
    publishing would otherwise open pull requests because its base
    named one. Publishing is the project's to turn on.

    :param merged: The merged document.
    :param project: The project file's document.
    :returns: *merged*, its publish mode ``none`` when only a base
        wrote ``publish:``.
    """
    publish = merged.get('publish')
    if isinstance(publish, dict) and project.get('publish') is None:
        return {**merged, 'publish': {**publish, 'mode': 'none'}}
    return merged


def _base_path(value: object, declared_in: Path) -> Path:
    """
    The base file an ``extends:`` names.

    :param value: The ``extends:`` value.
    :param declared_in: The file that wrote it.
    :returns: The base's path, resolved against *declared_in*'s folder.
    :raises PipelineError: If it is not a non-empty string.
    """
    if not isinstance(value, str) or not value.strip():
        raise PipelineError(
            f'{declared_in.name}: extends must be the path of the base '
            f'file, relative to this one'
        )
    return (declared_in.parent / value.strip()).resolve()


def _merge(base: dict[str, object], over: dict[str, object]) -> dict:
    """
    *over* merged onto *base*.

    :param base: The base's document.
    :param over: The file that extends it.
    :returns: A new mapping: mappings merged key by key, any other value
        of *over* in place of the base's, and a null in *over* leaving
        the base's value as it was.
    """
    merged = dict(base)
    for key, value in over.items():
        if value is None and key in merged:
            continue
        below = merged.get(key)
        if isinstance(value, dict) and isinstance(below, dict):
            merged[key] = _merge(below, value)
        else:
            merged[key] = value
    return merged


def _anchored(doc: dict[str, object], folder: Path) -> dict[str, object]:
    """
    *doc* with its agents' relative paths made absolute.

    An agent's ``prompt_file`` and ``skills`` are the only paths a base
    may hold: the other paths are the project's settings. A value that
    is not a string is left for validation to refuse.

    :param doc: A base file's document.
    :param folder: The base file's folder.
    :returns: A new document.
    """
    agents = doc.get('agents')
    if not isinstance(agents, dict):
        return dict(doc)
    return {
        **doc,
        'agents': {
            name: _anchored_agent(entry, folder)
            for name, entry in agents.items()
        },
    }


def _anchored_agent(entry: object, folder: Path) -> object:
    """:returns: An agent entry, its paths made absolute."""
    if not isinstance(entry, dict):
        return entry
    return {
        key: _absolute(value, folder) if key in _AGENT_FILE_KEYS else value
        for key, value in entry.items()
    }


def _absolute(value: object, folder: Path) -> object:
    """:returns: *value* joined to *folder*, when it is a path."""
    if isinstance(value, str) and value.strip():
        return str(folder / value.strip())
    return value


def read(fpath: Path, shown: str | Path) -> object:
    """
    Read and parse one pipeline file's YAML.

    :param fpath: The file, resolved.
    :param shown: The path to name in a message.
    :returns: The parsed YAML, not yet validated.
    :raises PipelineError: When the file cannot be read, is not YAML,
        or defines a key twice.
    """
    try:
        raw_text = fpath.read_text(encoding='utf-8')
    except OSError as exc:
        raise PipelineError(f'cannot read pipeline file {shown!r}') from exc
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
        raise PipelineError(f'invalid YAML in {shown!r}: {exc}') from exc
