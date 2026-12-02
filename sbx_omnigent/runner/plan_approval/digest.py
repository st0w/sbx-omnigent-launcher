"""
A plan approved by a record naming its digest, not by a typed word.

A run an agent starts takes its approval from the agent's approve tool,
which a person allows on an approval card (see ``ORCHESTRATION_PLAN``,
Stage 4). The tool cannot type in the planner session, and nothing in
that session tells who typed a message, so a typed ``APPROVED`` does not
count here. Instead the approval is a record beside the run's status
record, naming the digest of the exact plan approved. The run goes on
only when that digest is the digest of the planner's newest message, so
an approval of one plan never lets a different one through: a planner
that writes again after the person read the plan makes the approval
stale, and it is refused.

While it waits, the run publishes what it would approve: the planner's
newest message beside the status record, and its digest in the status
record, so the agent approves what the run will build and nothing else.
The record is written by the approval unit, which runs as the runner's
own user, so a record anyone else could have written is refused.
"""

from __future__ import annotations

import contextlib
import os
import tempfile
import time
from collections.abc import Callable
from typing import Protocol

import click

from sbx_omnigent.runner.plan_approval.approval_record import (
    RecordRefused,
    approval_path,
    take,
)
from sbx_omnigent.runner.status import (
    CANDIDATE_SUFFIX,
    RunStatus,
    plan_digest,
)
from sbx_omnigent.swarm_session import (
    _PLAN_APPROVAL_TAIL,
    PlanDecision,
    SwarmSessionError,
    SwarmSessionGone,
    _assistant_reply_items,
    _is_bare_approval,
    _item_message_text,
)

#: A session's status while its agent is not in a turn.
_IDLE = 'idle'


class _Sessions(Protocol):
    """What the wait reads from, and posts to, the planner session."""

    def get_status(self, session_id: str) -> dict[str, object]:
        """:returns: The session's snapshot."""
        ...

    def read_items(
        self, session_id: str, *, tail: int | None = None
    ) -> list[dict[str, object]]:
        """:returns: The session's items, oldest first."""
        ...

    def post_notice(
        self, session_id: str, headline: str, details: str = ''
    ) -> bool:
        """:returns: Whether the notice was posted."""
        ...


def candidate_path(runs: str, run_id: str) -> str:
    """
    Where the plan an approval would approve is published.

    :param runs: The folder the run's folder is in.
    :param run_id: The run id, already validated.
    :returns: ``<runs>/<run_id>.plan.md``.
    """
    return os.path.join(runs, f'{run_id}{CANDIDATE_SUFFIX}')


class DigestApproval:
    """
    Waits for an approval record naming the newest plan's digest.

    :param sessions: Reads the planner session, and posts notices to it.
    :param status: The run's status record.
    :param runs: The folder the run's folder is in.
    :param run_id: The run id.
    :param poll: Seconds between checks.
    :param sleep: Waits between checks (injected in tests).
    :param echo: Where the run's console lines go.
    """

    def __init__(
        self,
        sessions: _Sessions,
        *,
        status: RunStatus,
        runs: str,
        run_id: str,
        poll: float = 5.0,
        sleep: Callable[[float], None] = time.sleep,
        echo: Callable[[str], None] = click.echo,
    ) -> None:
        self._sessions = sessions
        self._status = status
        self._record = approval_path(runs, run_id)
        self._candidate = candidate_path(runs, run_id)
        self._poll = poll
        self._sleep = sleep
        self._echo = echo
        #: The last refusal, so one that repeats is reported once.
        self._refusal: str | None = None

    def wait(self, session: str, phrases: tuple[str, ...]) -> PlanDecision:
        """
        Block until a record approves the planner's newest message.

        A record is decided only while the planner is idle, against its
        newest message, and is used up either way. There is no time
        limit, as with a typed approval.

        :param session: The planner session.
        :param phrases: The approval phrases that count now.
        :returns: The plan approved, and the phrase approved with.
        :raises SwarmSessionGone: When the planner session is gone.
        """
        typed = self._typed(session, phrases, None)
        self._sessions.post_notice(
            session,
            'Approve through your campaign agent: a typed APPROVED does '
            'not count in this run',
            'Ask questions and ask for changes here as usual. The plan '
            'is approved only by the approve card your agent raises, '
            "which names this plan's digest. A plan written after that "
            'approval needs an approval of its own.',
        )
        shown: str | None = None
        while True:
            plan = self._settled_plan(session)
            if plan is not None and plan != shown:
                self._publish(plan)
                shown = plan
            typed = self._typed(session, phrases, typed)
            if plan is not None:
                decision = self._decide(session, plan, phrases)
                if decision is not None:
                    return decision
            self._sleep(self._poll)

    def _decide(
        self, session: str, plan: str, phrases: tuple[str, ...]
    ) -> PlanDecision | None:
        """
        Use up the approval record, if there is one, against *plan*.

        :param session: The planner session.
        :param plan: The planner's newest message.
        :param phrases: The approval phrases that count now.
        :returns: The decision, or ``None`` for no record or a refused
            one.
        """
        try:
            record = take(self._record)
        except RecordRefused as exc:
            self._refuse(session, str(exc))
            return None
        if record is None:
            self._refusal = None
            return None
        if record.phrase not in phrases:
            self._refuse(
                session,
                f'{record.phrase} counts only after a plan check raised '
                f'disputes; approve with APPROVED',
            )
            return None
        if record.digest != plan_digest(plan):
            self._refuse(
                session,
                f'the approval names {record.digest[:19]}, which does not '
                f'match the plan now in the planner session '
                f'({(plan_digest(plan) or "")[:19]}): approve the plan '
                f'as it stands',
            )
            return None
        self._echo(
            f'[plan] approval of {record.digest[:19]} received '
            f'({len(plan)} chars approved).'
        )
        return PlanDecision(plan=plan, phrase=record.phrase)

    def _settled_plan(self, session: str) -> str | None:
        """
        The planner's newest message, once it has stopped writing.

        :param session: The planner session.
        :returns: Its newest message, or ``None`` while it is in a
            turn, has said nothing, or cannot be read.
        :raises SwarmSessionGone: When the session is gone.
        """
        try:
            if self._sessions.get_status(session).get('status') != _IDLE:
                return None
            items = self._sessions.read_items(
                session, tail=_PLAN_APPROVAL_TAIL
            )
        except SwarmSessionGone as exc:
            raise SwarmSessionGone(
                f'plan approval for {session} cannot arrive: the session '
                f'is gone ({exc.message})'
            ) from exc
        except SwarmSessionError:
            return None
        replies = _assistant_reply_items(items)
        return replies[-1][1] if replies else None

    def _typed(
        self,
        session: str,
        phrases: tuple[str, ...],
        seen: set[str] | None,
    ) -> set[str] | None:
        """
        Answer an approval typed in the session: it does not count.

        :param session: The planner session.
        :param phrases: The approval phrases.
        :param seen: Typed approvals already answered, or ``None`` at
            the start of the wait, when every one already there is
            taken as answered.
        :returns: The typed approvals answered so far; ``None`` until
            the session has been read once.
        """
        try:
            items = self._sessions.read_items(
                session, tail=_PLAN_APPROVAL_TAIL
            )
        except SwarmSessionError:
            return seen
        typed = {
            item_id
            for item in items
            if item.get('type') == 'message'
            and item.get('role') == 'user'
            and isinstance(item_id := item.get('id'), str)
            and _is_bare_approval(_item_message_text(item), phrases)
        }
        if seen is None:
            return typed
        if typed - seen:
            self._sessions.post_notice(
                session,
                'A typed approval does not count here: approve through '
                'your campaign agent',
                'This run was started by an agent, so only its approve '
                'card approves the plan.',
            )
        return seen | typed

    def _publish(self, plan: str) -> None:
        """
        Publish the plan an approval would approve, and its digest.

        Best-effort, like the status record: publishing must never
        fail the run.

        :param plan: The planner's newest message.
        """
        folder = os.path.dirname(self._candidate)
        try:
            fd, staged = tempfile.mkstemp(dir=folder, prefix='.plan-')
            try:
                with os.fdopen(fd, 'w', encoding='utf-8') as fh:
                    fh.write(plan)
                os.chmod(staged, 0o644)
                os.replace(staged, self._candidate)
            except BaseException:
                with contextlib.suppress(OSError):
                    os.unlink(staged)
                raise
        except OSError as exc:
            self._echo(f'[plan] could not publish the plan: {exc}')
        self._status.candidate(plan)

    def _refuse(self, session: str, reason: str) -> None:
        """
        Record, print and show why an approval was refused.

        A refusal that repeats the last one, such as a folder left in
        the record's place, is reported only once.

        :param session: The planner session.
        :param reason: Why.
        """
        if reason == self._refusal:
            return
        self._refusal = reason
        self._status.refused(reason)
        self._echo(f'[plan] approval refused: {reason}')
        self._sessions.post_notice(
            session, 'An approval was refused', reason
        )


def approval_source(
    mode: str,
    sessions: _Sessions,
    *,
    status: RunStatus,
    runs: str,
    run_id: str,
) -> DigestApproval | None:
    """
    The approval source ``--plan-approval`` names.

    :param mode: ``'session'`` or ``'digest'``.
    :param sessions: The run's session client.
    :param status: The run's status record.
    :param runs: The folder the run's folder is in.
    :param run_id: The run id.
    :returns: A :class:`DigestApproval` for ``'digest'``; ``None`` for
        ``'session'``, the runner's own default.
    """
    if mode != 'digest':
        return None
    return DigestApproval(sessions, status=status, runs=runs, run_id=run_id)
