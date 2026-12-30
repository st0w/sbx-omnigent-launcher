"""
Where a run's folder, hub and node clones are, and what it records.

Everything a run keeps on disk sits under its folder in the worktree
root, except the records that outlive it (see
:class:`~sbx_omnigent.record_paths.RecordPaths`).
"""

from __future__ import annotations

import contextlib
import json
import os

import click

from sbx_omnigent.record_paths import RecordPaths
from sbx_omnigent.safe_names import validate_name


class RunFiles:
    """
    The paths of a run and the state and artifacts filed there.

    :param worktree_root: Host dir holding every run's folder.
    :param records: Where the records that outlive a run are filed.
    """

    def __init__(self, *, worktree_root: str, records: RecordPaths) -> None:
        self._worktree_root = worktree_root
        self._records = records

    def run_dir(self, run_id: str) -> str:
        """:returns: The run's directory under ``worktree_root``."""
        return os.path.join(
            self._worktree_root, validate_name(run_id, 'run id')
        )

    def run_state_path(self, run_id: str) -> str:
        """
        :returns: The run's state file, beside its hub clone.

        Lives in the RUN dir, not the repo: it is orchestrator
        bookkeeping, never something a node commits or an agent sees.
        """
        return os.path.join(self.run_dir(run_id), 'state.json')

    def write_run_state(self, run_id: str, payload: dict) -> bool:
        """
        Persist a run's node bookkeeping, atomically and best-effort.

        Committed work already survives a crash — every writer's tree is
        on a hub branch. What does NOT survive is the bookkeeping: which
        nodes ran, and the outputs that exist only in memory (an
        approved plan of record, a judge's selection). Losing those is
        what forces a whole run to be repeated, so they are written out
        as the run proceeds.

        Written via a temp file + rename so a crash mid-write can never
        leave a half-parsed state behind. NEVER raises: bookkeeping must
        not be able to fail a run that is otherwise succeeding.

        :param run_id: Pipeline run id.
        :param payload: JSON-serializable run state.
        :returns: Whether the state was written.
        """
        path = self.run_state_path(run_id)
        tmp = f'{path}.tmp'
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(tmp, 'w', encoding='utf-8') as handle:
                json.dump(payload, handle, indent=2, sort_keys=True)
            os.replace(tmp, path)
            return True
        except (OSError, TypeError, ValueError):
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            return False

    def write_run_artifact(
        self, run_id: str, relpath: str, content: str
    ) -> bool:
        """
        Write a durable text artifact into the run directory.

        For records that must outlive the thing that produced them. A
        reviewer's report is the case this exists for: its microVM is
        disposed the moment it votes, and deleting the session deletes
        the transcript, so the report has to be written down BEFORE the
        vote is acted on. The run directory now survives a failed run,
        which makes it the right home — a blocked run keeps the reports
        that explain why it blocked.

        Best-effort and never raises, like :meth:`write_run_state`:
        recording something must not be able to fail a run that is
        otherwise succeeding. Written via temp + rename so a crash
        cannot leave a half-written record.

        :param run_id: Pipeline run id.
        :param relpath: Destination path under the run dir (may be
            nested). Rejected if absolute or escaping the run dir.
        :param content: File contents.
        :returns: Whether the artifact was written.
        """
        if not relpath or os.path.isabs(relpath):
            return False
        try:
            root = os.path.realpath(self.run_dir(run_id))
            full = os.path.realpath(os.path.join(root, relpath))
            if full == root or os.path.commonpath([full, root]) != root:
                return False
            os.makedirs(os.path.dirname(full), exist_ok=True)
            tmp = f'{full}.tmp'
            with open(tmp, 'w', encoding='utf-8') as handle:
                handle.write(content)
            os.replace(tmp, full)
            return True
        except (OSError, ValueError, click.ClickException):
            return False

    def read_run_state(self, run_id: str) -> dict | None:
        """
        Read a run's persisted state, or ``None`` when unusable.

        :param run_id: Pipeline run id.
        :returns: The state mapping, or ``None`` when absent,
            unreadable, or not a JSON object.
        """
        try:
            with open(self.run_state_path(run_id), encoding='utf-8') as fh:
                state = json.load(fh)
        except (OSError, ValueError):
            return None
        return state if isinstance(state, dict) else None

    def read_run_artifact(self, run_id: str, relpath: str) -> str | None:
        """
        Read back a text artifact written by :meth:`write_run_artifact`.

        :param run_id: Pipeline run id.
        :param relpath: Its path under the run dir. Rejected if absolute
            or escaping the run dir.
        :returns: Its text, or ``None`` if it is missing, unreadable or
            outside the run dir.
        """
        if not relpath or os.path.isabs(relpath):
            return None
        try:
            root = os.path.realpath(self.run_dir(run_id))
            full = os.path.realpath(os.path.join(root, relpath))
            if full == root or os.path.commonpath([full, root]) != root:
                return None
            with open(full, encoding='utf-8') as handle:
                return handle.read()
        except (OSError, ValueError):
            return None

    def run_repo(self, run_id: str) -> str:
        """:returns: The run's shared hub clone path."""
        return os.path.join(self.run_dir(run_id), 'repo')

    def nodes_dir(self, run_id: str) -> str:
        """:returns: The dir holding per-node clones for a run."""
        return os.path.join(self.run_dir(run_id), 'nodes')

    def node_worktree_path(self, run_id: str, node_id: str) -> str:
        """:returns: A node's isolated clone path."""
        return os.path.join(
            self.nodes_dir(run_id), validate_name(node_id, 'node id')
        )

    def metrics_path(self, run_id: str) -> str:
        """:returns: Where a run's disk measurements are recorded."""
        return self._records.metrics(validate_name(run_id, 'run id'))

    def retained_bundle_path(self, run_id: str, node_id: str) -> str:
        """:returns: Where a node's retained bundle lives."""
        return self._records.retained_bundle(
            validate_name(run_id, 'run id'),
            validate_name(node_id, 'node id'),
        )
