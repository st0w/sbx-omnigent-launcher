"""Where a plan's approval comes from.

A human sends an approval phrase in the planner's session, or an
approval record names the plan's digest. The plan gate asks its source
for a decision and does not care how the source gets one. A final gate,
such as an approval on GitHub, can then hold the plan the session
settled until it is approved where an agent cannot approve it.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from sbx_omnigent.runner.plan_approval.approved import (
    ApprovedPlan,
    ChangesAsked,
)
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


class FinalGate(Protocol):
    """Holds a plan settled in its session until it is approved."""

    def approve(
        self,
        session: str,
        key: str,
        plan_path: str,
        plan: str,
        *,
        accepted: Sequence[str] = (),
    ) -> ApprovedPlan | ChangesAsked:
        """
        Block until the final *plan* is approved, or changes are asked.

        :param session: The planner session.
        :param key: The plan's name: its stage, or ``<module>-<stage>``.
        :param plan_path: Where the plan goes in the repository.
        :param plan: The final plan.
        :param accepted: Disputes the plan was accepted over.
        :returns: Where the approval is, or the changes asked.
        :raises KeyboardInterrupt: On Ctrl-C while waiting.
        """
        ...

    def confirm(
        self, key: str, approved: ApprovedPlan, plan_path: str, plan: str
    ) -> None:
        """
        Refuse a resumed *plan* that its approval no longer approves.

        :param key: The plan's name: its stage, or ``<module>-<stage>``.
        :param approved: Its approval, as the run state recorded it.
        :param plan_path: Where the plan sits in the repository.
        :param plan: The plan the resumed run would build on.
        :raises PipelineRunError: When it is not approved any more.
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
