"""Where a plan's approval comes from.

One source today: a human sends an approval phrase in the planner's
session. The plan gate asks its source for a decision and does not
care how the source gets one, so another source, such as an approval
bound to a fingerprint of the plan, plugs in without the gate
changing.
"""

from __future__ import annotations

from typing import Protocol

from sbx_omnigent.runner.status import RunStatus
from sbx_omnigent.swarm_session import PlanDecision, SwarmSessionClient


class ApprovalSource(Protocol):
    """Blocks until a plan is approved, and says how."""

    def wait(self, session: str, phrases: tuple[str, ...]) -> PlanDecision:
        """
        Block until the plan in *session* is approved.

        :param session: The planner session.
        :param phrases: The approval phrases that count, uppercase.
        :returns: The plan approved, and the phrase sent.
        :raises KeyboardInterrupt: On Ctrl-C while waiting.
        :raises SwarmSessionError: When the wait is lost.
        """
        ...


class SessionApproval:
    """
    A human approves the plan by typing a phrase in its session.

    :param sessions: Reads the planner session's items.
    """

    def __init__(self, sessions: SwarmSessionClient) -> None:
        self._sessions = sessions

    def wait(self, session: str, phrases: tuple[str, ...]) -> PlanDecision:
        """
        Block until a turn in *session* is exactly an approval phrase.

        See :meth:`SwarmSessionClient.wait_for_plan_decision` for what
        counts. There is no time limit.

        :param session: The planner session.
        :param phrases: The approval phrases that count, uppercase.
        :returns: The plan approved, and the phrase sent.
        :raises KeyboardInterrupt: On Ctrl-C while waiting.
        :raises SwarmSessionError: When the session is gone.
        """
        return self._sessions.wait_for_plan_decision(
            session, approval_phrases=phrases
        )


class RecordedApproval:
    """
    Another source's wait, kept in the run's status record.

    The record says the run waits for an approval, in which session,
    and since when, so an agent or a person checking on the run knows
    it is the human's move and where to make it.

    :param source: Where the approval comes from.
    :param status: The run's status record.
    """

    def __init__(self, source: ApprovalSource, *, status: RunStatus) -> None:
        self._source = source
        self._status = status

    def wait(self, session: str, phrases: tuple[str, ...]) -> PlanDecision:
        """
        Wait on the source, recorded as awaiting approval meanwhile.

        :param session: The planner session.
        :param phrases: The approval phrases that count, uppercase.
        :returns: The source's decision.
        :raises KeyboardInterrupt: On Ctrl-C while waiting.
        :raises SwarmSessionError: When the wait is lost.
        """
        self._status.awaiting_approval(session)
        try:
            return self._source.wait(session, phrases)
        finally:
            self._status.approval_ended()
