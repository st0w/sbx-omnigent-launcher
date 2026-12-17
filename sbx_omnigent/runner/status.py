"""A run's status, in a file an outside agent can read.

An agent that starts a run, or a person checking on one, could tell
what it was doing only from the console, and how it ended only from a
line of that console's last output. This record answers both: the
phase, the stage and module running, whether the run waits for a plan
approval and in which session, a digest of the plan in force, and the
outcome.

It lives beside the run folder, as ``<run>.status.json``, not inside
it: a clean finish removes the run folder, and the outcome is the one
thing that must outlive it. A ``.`` is allowed in a run id, so a run
could be named after another run's record: see
:func:`~sbx_omnigent.runner.run_folder.runs_root`, which refuses such
an id.

Written as the run advances, atomically and best-effort like the run's
``state.json``: recording a run must never fail it.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import threading
from collections.abc import Callable, Iterable
from datetime import UTC, datetime

import click

#: What a run's record is called, after the run id.
STATUS_SUFFIX = '.status.json'

#: What a run's plan approval is called, after the run id (see
#: :mod:`sbx_omnigent.runner.plan_approval.digest`).
APPROVAL_SUFFIX = '.approval.json'

#: What the plan an approval would approve is called, after the run id.
CANDIDATE_SUFFIX = '.plan.md'

#: Every file kept beside a run's folder, named after the run id.
RECORD_SUFFIXES = (STATUS_SUFFIX, APPROVAL_SUFFIX, CANDIDATE_SUFFIX)

#: Bumped when a field changes meaning or goes away.
_VERSION = 1

#: The most of an error message the record keeps.
_ERROR_LIMIT = 4000


def status_path(runs: str, run_id: str) -> str:
    """
    Where a run's status record lives.

    :param runs: The folder the run's folder is in.
    :param run_id: The run id, already validated.
    :returns: ``<runs>/<run_id>.status.json``.
    """
    return os.path.join(runs, f'{run_id}{STATUS_SUFFIX}')


def plan_digest(plan: str | None) -> str | None:
    """
    A fingerprint of a plan, to tell one approved plan from another.

    :param plan: The plan text.
    :returns: ``sha256:<hex>`` of the stripped plan, or ``None`` for no
        plan or a blank one.
    """
    if not plan or not plan.strip():
        return None
    digest = hashlib.sha256(plan.strip().encode('utf-8')).hexdigest()
    return f'sha256:{digest}'


def _now() -> str:
    """:returns: The time now, in UTC, as ISO 8601."""
    return datetime.now(tz=UTC).isoformat(timespec='seconds')


class RunStatus:
    """
    The status record of one run, kept current as the run advances.

    :param path: Where to write it, or ``None`` to keep it in memory
        only (a runner built outside the command, as in tests).
    :param run_id: The run id.
    :param pipeline: The pipeline's name.
    :param clock: Returns the time now as text; injected in tests.
    """

    def __init__(
        self,
        path: str | None,
        *,
        run_id: str,
        pipeline: str,
        clock: Callable[[], str] = _now,
    ) -> None:
        self._path = path
        self._clock = clock
        self._lock = threading.Lock()
        self.record: dict[str, object] = {
            'version': _VERSION,
            'pipeline': pipeline,
            'run_id': run_id,
            'pid': os.getpid(),
            'resumed': False,
            'started_at': None,
            'updated_at': None,
            'finished_at': None,
            'phase': 'starting',
            'module': None,
            'stage': None,
            'awaiting_approval': False,
            'awaiting_since': None,
            'planner_session': None,
            'candidate_digest': None,
            'approval_refused': None,
            'plan_pull': None,
            'plan_digest': None,
            'outcome': None,
            'blocked_stage': None,
            'published': [],
            'error': None,
        }

    def start(self, *, resumed: bool) -> None:
        """
        Record that the run has begun.

        :param resumed: Whether it continues an earlier attempt.
        """
        self._update(resumed=resumed, started_at=self._clock())

    def stage(
        self, stage_id: str, *, module: str | None, planning: bool
    ) -> None:
        """
        Record the top-level stage that starts now.

        :param stage_id: The stage.
        :param module: The module it runs for, if any.
        :param planning: Whether the stage is a planner.
        """
        self._update(
            phase='planning' if planning else 'building',
            stage=stage_id,
            module=module,
        )

    def awaiting_approval(self, session: str) -> None:
        """
        Record that the run waits for a human to approve the plan.

        :param session: The planner session the approval is sent in.
        """
        self._update(
            phase='awaiting-approval',
            awaiting_approval=True,
            awaiting_since=self._clock(),
            planner_session=session,
        )

    def awaiting_review(self, session: str, pull: str) -> None:
        """
        Record that the run waits for the plan's approval on GitHub.

        The pull request stays in the record once the wait is over, so
        the approval can be found from the run.

        :param session: The planner session.
        :param pull: The plan pull request's web address.
        """
        self._update(
            phase='awaiting-approval',
            awaiting_approval=True,
            awaiting_since=self._clock(),
            planner_session=session,
            plan_pull=pull,
        )

    def approval_ended(self) -> None:
        """Record that the wait for approval is over, either way."""
        self._update(
            phase='planning',
            awaiting_approval=False,
            awaiting_since=None,
            candidate_digest=None,
            approval_refused=None,
        )

    def candidate(self, plan: str) -> None:
        """
        Record the digest of the plan an approval would approve now.

        :param plan: The planner's newest message.
        """
        self._update(candidate_digest=plan_digest(plan))

    def refused(self, reason: str) -> None:
        """
        Record why the last approval was refused.

        :param reason: Why, in a sentence.
        """
        self._update(approval_refused=reason[:_ERROR_LIMIT])

    def plan(self, plan: str | None) -> None:
        """
        Record which plan is in force.

        :param plan: The plan the run builds to, or ``None``.
        """
        self._update(plan_digest=plan_digest(plan))

    def finish(
        self,
        outcome: str,
        *,
        blocked_stage: str | None = None,
        published: Iterable[str] = (),
    ) -> None:
        """
        Record how the run ended without an error.

        :param outcome: ``'completed'``, ``'blocked'``,
            ``'provisioned'`` or ``'interrupted'``.
        :param blocked_stage: The review gate that blocked, if any.
        :param published: What the run published.
        """
        self._update(
            phase='finished',
            awaiting_approval=False,
            awaiting_since=None,
            finished_at=self._clock(),
            outcome=outcome,
            blocked_stage=blocked_stage,
            published=list(published),
        )

    def failed(self, exc: BaseException) -> None:
        """
        Record that the run ended on an error.

        :param exc: The error.
        """
        message = (
            exc.format_message()
            if isinstance(exc, click.ClickException)
            else str(exc)
        )
        self._update(
            phase='finished',
            awaiting_approval=False,
            awaiting_since=None,
            finished_at=self._clock(),
            outcome='failed',
            error=f'{type(exc).__name__}: {message}'[:_ERROR_LIMIT],
        )

    def _update(self, **fields: object) -> None:
        """
        Change some fields and write the record out.

        :param fields: The fields to change.
        """
        with self._lock:
            self.record.update(fields, updated_at=self._clock())
            if self._path is not None:
                self._write(self._path)

    def _write(self, path: str) -> None:
        """
        Write the record atomically; never raise.

        :param path: Where to write it.
        """
        tmp = f'{path}.tmp'
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(tmp, 'w', encoding='utf-8') as handle:
                json.dump(self.record, handle, indent=2, sort_keys=True)
            os.replace(tmp, path)
        except (OSError, TypeError, ValueError):
            with contextlib.suppress(OSError):
                os.unlink(tmp)
