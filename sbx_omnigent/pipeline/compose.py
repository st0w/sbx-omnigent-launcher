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
    project = project_file(raw, shown)
    merged, sources = onto_bases(project, fpath)
    return publish_off_unless_asked(merged, project), sources


def project_file(raw: dict, shown: str | Path) -> dict:
    """
    A project file's document, held to the project tier.

    :param raw: The file's document, as read.
    :param shown: The file, as a message names it.
    :returns: The document, its ``publish:`` shorthand written out.
    :raises PipelineError: If it sets what a project file may not.
    """
    project = _written_out(raw)
    tiers.check(project, tiers.PROJECT, shown)
    return project


def base_file(raw: object, shown: str | Path) -> dict:
    """
    A base's document, held to the base tier.

    :param raw: The file's document, as read.
    :param shown: The file, as a message names it.
    :returns: The document, its ``publish:`` shorthand written out.
    :raises PipelineError: If it is not a mapping, or sets what a base
        may not.
    """
    if not isinstance(raw, dict):
        raise PipelineError(f'{shown} is a base, and must be a mapping')
    base = _written_out(raw)
    tiers.check(base, tiers.BASE, shown)
    return base


def onto_bases(doc: dict, fpath: Path) -> tuple[dict, tuple[Path, ...]]:
    """
    *doc* merged onto every base it extends, nearest last.

    Each base is held to the base tier before its merge.

    :param doc: The document of the file at *fpath*, already held to
        its own tier.
    :param fpath: The file it came from, resolved.
    :returns: The merged document, without ``extends:``, and the files
        it came from, *fpath* first.
    :raises PipelineError: When a base cannot be read, is not a
        mapping, sets what a base may not, or the files extend each
        other in a circle.
    """
    merged = dict(doc)
    sources = [fpath]
    while merged.get('extends') is not None:
        base_path = _base_path(merged.pop('extends'), sources[-1])
        if base_path in sources:
            raise PipelineError(
                f'{sources[-1].name} extends {base_path}, which is already '
                f'one of its bases: the files extend each other in a circle'
            )
        base = base_file(read(base_path, base_path), base_path)
        # The base's own `extends:` is followed next, its path read
        # against the base's folder.
        merged = merge(_anchored(base, base_path.parent), merged)
        sources.append(base_path)
    merged.pop('extends', None)
    return merged, tuple(sources)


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


def publish_off_unless_asked(merged: dict, project: dict) -> dict:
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
    :returns: The base's path: an absolute one as written, a relative
        one resolved against *declared_in*'s folder.
    :raises PipelineError: If it is not a non-empty string.
    """
    if not isinstance(value, str) or not value.strip():
        raise PipelineError(
            f'{declared_in.name}: extends must be the path of the base '
            f'file, relative to this one'
        )
    return (declared_in.parent / value.strip()).resolve()


def merge(base: dict[str, object], over: dict[str, object]) -> dict:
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
            merged[key] = merge(below, value)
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
