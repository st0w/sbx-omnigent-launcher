"""
Resume a run whose pipeline was read from its repository.

A run's folder is ``<runs>/<pipeline>/<run>``, under its pipeline's
name (see :mod:`sbx_omnigent.runner.run_folder`). With ``-c`` that name
is read from the file before the run is looked for. With
``--pipeline-in-repo`` it cannot be: the pipeline must be read at the
commit the run started from, and that commit is recorded in the run's
folder (see :mod:`sbx_omnigent.runner.pipeline_source`).

So the run is found by its id among every pipeline's folders, by a
record naming the same repository and path, and only then is the
pipeline read, at the recorded commit, and held to the name of the
folder the run was found in.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator

import click
from pydantic import ValidationError

from sbx_omnigent.mirrors import repo_identity
from sbx_omnigent.runner.pipeline_source import RECORD, PipelineSource
from sbx_omnigent.runner.repo_pipeline import RepoPipeline, read_pipeline
from sbx_omnigent.runner.run_folder import RUNS_DIR
from sbx_omnigent.worktrees import _validate_name

#: Reads the pipeline: :func:`read_pipeline`'s shape.
Read = Callable[..., RepoPipeline]


def read_resumed(
    mirror: str,
    base: str,
    run_id: str,
    repo_url: str,
    path: str,
    *,
    read: Read = read_pipeline,
) -> RepoPipeline:
    """
    Read a resumed run's pipeline at the commit the run started from.

    :param mirror: The mirror of *repo_url*, just fetched.
    :param base: The folder whose ``runs`` holds every pipeline's runs.
    :param run_id: ``--run-id``.
    :param repo_url: ``--publish-repo``.
    :param path: ``--pipeline-in-repo``.
    :param read: Reads the pipeline (injected in tests).
    :returns: The pipeline, as the run started with it.
    :raises click.ClickException: When the run or its record cannot be
        found or read, the commit is not on the default branch, or the
        pipeline read there is refused or named otherwise.
    """
    name, source = find_resumed(base, run_id, repo_url, path)
    click.echo(
        f'[resume] run {run_id} started from {source.commit}: its '
        f'pipeline is read there'
    )
    found = read(mirror, repo_url, path, at=source.commit)
    if found.config.name != name:
        found.release()
        raise click.ClickException(
            f'cannot resume run {run_id!r}: the pipeline at '
            f'{source.commit[:12]} is named {found.config.name!r}, but '
            f'the run is kept under {name!r}'
        )
    return found


def find_resumed(
    base: str, run_id: str, repo_url: str, path: str
) -> tuple[str, PipelineSource]:
    """
    Find a run, by its id, that read *path* from *repo_url*.

    :param base: The folder whose ``runs`` holds every pipeline's runs.
    :param run_id: The run id.
    :param repo_url: The repository.
    :param path: The pipeline's path in it.
    :returns: The name of the pipeline folder the run is in, and where
        its pipeline was read.
    :raises click.ClickException: For an invalid run id, a record that
        cannot be read, no such run, or more than one.
    """
    run = _validate_name(run_id, 'run id')
    runs = os.path.join(base, RUNS_DIR)
    found = [
        (name, source)
        for name, source in _records(runs, run)
        if repo_identity(source.repo) == repo_identity(repo_url)
        and source.path == path
    ]
    if not found:
        raise click.ClickException(
            f'cannot resume run {run!r}: no run of that id in {runs} '
            f'read {path} from {repo_url}. A run started with -c is '
            f'resumed with -c.'
        )
    if len(found) > 1:
        names = ', '.join(name for name, _source in found)
        raise click.ClickException(
            f'cannot resume run {run!r}: the runs of pipelines {names} '
            f'in {runs} each have that id and read {path}. Remove the '
            f'one not to resume.'
        )
    return found[0]


def _records(runs: str, run: str) -> Iterator[tuple[str, PipelineSource]]:
    """
    Every pipeline's record for run *run*.

    :param runs: The folder of every pipeline's runs.
    :param run: The run id, already checked.
    :returns: Each pipeline folder's name and its run's record.
    :raises click.ClickException: If a record cannot be read.
    """
    if not os.path.isdir(runs):
        return
    for name in sorted(os.listdir(runs)):
        record = os.path.join(runs, name, run, RECORD)
        if os.path.isfile(record):
            yield name, _read(record)


def _read(record: str) -> PipelineSource:
    """
    Read one record of where a run's pipeline was read.

    :param record: Its path.
    :returns: The record.
    :raises click.ClickException: If it cannot be read, or is not one
        the launcher writes.
    """
    try:
        with open(record, encoding='utf-8') as handle:
            return PipelineSource.model_validate_json(handle.read())
    except OSError as exc:
        raise click.ClickException(
            f'cannot read {record}: {exc.strerror}'
        ) from exc
    except (ValidationError, UnicodeDecodeError) as exc:
        raise click.ClickException(
            f'{record} is not a record of where a run read its '
            f'pipeline, as the launcher writes one'
        ) from exc
