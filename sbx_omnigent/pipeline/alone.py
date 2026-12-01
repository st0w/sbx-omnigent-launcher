"""
Checking a base, or a project file, without the other.

A base lives in a config repo and each project file in its project's
repo, so neither repo's checks can read the other file. Each is checked
on its own: held to its tier, then merged with a stand-in for what the
other tier supplies and run through every check the loader makes. A
stand-in supplies only what a pipeline cannot load without: a repo for
a base, a writer agent for a project file, and the other half of a
split ``image:``.

What spans both files, such as a base's ``image:`` that the project
file gives no ``setup``, is checked when the project file is loaded
whole.
"""

from __future__ import annotations

from pathlib import Path

from sbx_omnigent.pipeline.compose import (
    base_file,
    merge,
    onto_bases,
    project_file,
    publish_off_unless_asked,
    read,
)
from sbx_omnigent.pipeline.errors import PipelineError
from sbx_omnigent.pipeline.load import build
from sbx_omnigent.pipeline.model import PipelineConfig

#: Stands in for each setting a pipeline needs and the base supplies.
_FROM_A_BASE = {'agents': {'stand-in': {'template': 'coder'}}}

#: Stands in for each setting a pipeline needs and a project supplies.
_FROM_A_PROJECT = {'repo': 'stand-in'}

#: Stand-ins for the half of ``image:`` the other tier supplies.
_IMAGE_FROM_A_BASE = {'from': 'stand-in'}
_IMAGE_FROM_A_PROJECT = {'setup': 'true'}


def check_base(path: str | Path) -> PipelineConfig:
    """
    Check a base, and every base it extends, without a project.

    :param path: The base file.
    :returns: The config it loads as, with a stand-in repo.
    :raises PipelineError: When a file sets what a base may not, or the
        bases fail any check the loader makes.
    """
    fpath = Path(path).resolve()
    merged, sources = onto_bases(base_file(read(fpath, path), path), fpath)
    stand_in: dict[str, object] = dict(_FROM_A_PROJECT)
    if isinstance(merged.get('image'), dict):
        stand_in['image'] = _IMAGE_FROM_A_PROJECT
    doc = publish_off_unless_asked(merge(merged, stand_in), stand_in)
    return build(doc, fpath, sources)


def check_project(path: str | Path) -> PipelineConfig:
    """
    Check a project file without reading the base it extends.

    :param path: The project file.
    :returns: The config it loads as, with a stand-in agent.
    :raises PipelineError: When it extends no base, sets what a project
        file may not, or fails any check the loader makes.
    """
    fpath = Path(path).resolve()
    raw = read(fpath, path)
    if not isinstance(raw, dict) or raw.get('extends') is None:
        raise PipelineError(
            f'{path}: a project file names its base with extends:, and '
            f'this one does not. A file that extends nothing is a whole '
            f'pipeline: check it as one.'
        )
    project = project_file(raw, path)
    project.pop('extends')
    stand_in: dict[str, object] = dict(_FROM_A_BASE)
    if isinstance(project.get('image'), dict):
        stand_in['image'] = _IMAGE_FROM_A_BASE
    doc = publish_off_unless_asked(merge(stand_in, project), project)
    return build(doc, fpath, (fpath,))
