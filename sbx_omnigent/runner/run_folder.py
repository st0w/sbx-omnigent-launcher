"""Where a run's folder lives under the worktree root.

Run ids are short names the operator picks (``ingestion-m6``), and two
projects can pick the same one. So a run's folder sits under its
pipeline's name: ``<worktree_root>/runs/<pipeline>/<run>/``.

The ``runs`` level keeps this layout apart from the one before it, where
a run's folder sat directly under the root. A run started then with the
default id, the pipeline's own name, already has the folder
``<worktree_root>/<pipeline>/``. Nesting other runs inside it would let
that run's removal at a clean finish take them with it. For the same
reason the ``runs`` folder is refused when something else already holds
that name: an old run called ``runs``, or a swarm's worktree.

A run's status record sits beside its folder, as
``<run>.status.json`` (see :mod:`sbx_omnigent.runner.status`), and so
do its plan approval and the plan to approve. A run id that holds one
of their suffixes is refused: its folder would be another run's record,
or the reverse.

Only the runner's :class:`~sbx_omnigent.worktrees.WorktreeManager` is
pointed at the pipeline's folder, so every run path it builds follows.
The worktree root itself still holds what the server publishes there
(the egress policy, the agent image, the build lock), and the server's
mount check, which needs a path under the root, still passes.
"""

from __future__ import annotations

import os
from collections.abc import Callable

import click

from sbx_omnigent.runner.status import RECORD_SUFFIXES
from sbx_omnigent.worktrees import _validate_name

#: The folder under the worktree root that holds every pipeline's runs.
RUNS_DIR = 'runs'

#: A run folder's state file; its presence marks a run's folder.
_STATE_FILE = 'state.json'

#: What marks a folder as another tool's, when found in ``runs``: an
#: old run's state, or the git checkout of a swarm's worktree.
_FOREIGN_MARKERS = (_STATE_FILE, '.git')


def runs_root(
    worktree_root: str,
    pipeline_name: str,
    run_id: str,
    *,
    resume: bool,
    echo: Callable[[str], None] = click.echo,
) -> str:
    """
    The folder the runner's worktree manager works under.

    A run that is resumed and has a folder only in the old layout is
    continued there, so runs in flight when this layout came in still
    finish. Which pipeline started it is checked afterwards, from its
    state: see
    :func:`~sbx_omnigent.runner.resume.refuse_other_pipeline`.

    :param worktree_root: The server's ``sbx.worktree_root``, or the
        project's run root when the runner has one (see
        :mod:`sbx_omnigent.runner.run_root`).
    :param pipeline_name: The pipeline's name.
    :param run_id: The run id.
    :param resume: Whether the run is being resumed.
    :param echo: Output sink (injected in tests).
    :returns: ``<worktree_root>/runs/<pipeline>``, or the worktree root
        itself for a resumed run in the old layout.
    :raises click.ClickException: For a pipeline name or run id with
        characters a folder name can't safely have, a run id holding
        the suffix of a record kept beside a run (its status, its plan
        approval, the plan to approve), a fresh run whose folder
        exists, or
        when ``<worktree_root>/runs`` already belongs to an old run or
        a swarm.
    """
    name = _validate_name(pipeline_name, 'pipeline name')
    run = _validate_name(run_id, 'run id')
    for suffix in RECORD_SUFFIXES:
        if suffix in run:
            raise click.ClickException(
                f'invalid run id: {run!r} (a run id may not contain '
                f'{suffix!r}, which names records kept beside a run)'
            )
    runs = os.path.join(worktree_root, RUNS_DIR)
    _refuse_foreign(runs)
    root = os.path.join(runs, name)
    if resume and _old_layout_only(worktree_root, root, run):
        echo(
            f'[resume] run {run!r} was started before runs were kept in '
            f'per-pipeline folders; continuing it in '
            f'{os.path.join(worktree_root, run)}.'
        )
        return worktree_root
    if not resume and os.path.lexists(os.path.join(root, run)):
        # Refused in seconds, before any preflight. It used to be
        # refused only once the run began, after the image build and
        # the egress check, and the run's status record would have
        # said a run that was never started had failed.
        raise click.ClickException(
            f'run {run!r} already exists in {root}: --resume continues '
            f'it, or pick another --run-id.'
        )
    return root


def _refuse_foreign(runs: str) -> None:
    """
    Refuse a ``runs`` folder that something else already holds.

    :param runs: ``<worktree_root>/runs``.
    :raises click.ClickException: If it is an old run's folder or a
        swarm's worktree, whose removal would take every run with it.
    """
    for marker in _FOREIGN_MARKERS:
        if os.path.lexists(os.path.join(runs, marker)):
            raise click.ClickException(
                f"{runs} is where every pipeline's runs now go, but it "
                f'already belongs to a run or a swarm named '
                f'{RUNS_DIR!r} (it holds {marker}). Finish or remove '
                f'that one first.'
            )


def _old_layout_only(worktree_root: str, root: str, run_id: str) -> bool:
    """
    Whether a run has a folder in the old layout and none in the new.

    :param worktree_root: The worktree root.
    :param root: The pipeline's folder in the new layout.
    :param run_id: The run id.
    :returns: Whether to continue the run in the old layout.
    """
    if os.path.isdir(os.path.join(root, run_id)):
        return False
    old = os.path.join(worktree_root, run_id, _STATE_FILE)
    return os.path.isfile(old)
