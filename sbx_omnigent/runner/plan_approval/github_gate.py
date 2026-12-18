"""
The final gate on GitHub: no build starts before the person approves.

With ``--plan-approval github``, planning and its checks happen in the
planner session as with any run: typing ``APPROVED`` there sends a
version to the plan checks, and ``APPROVED AS IS`` accepts one over
their disputes. In a run an agent starts, the agent could type those
words too, so they only steer the planning; they never start a build.
Once the plan is final, this gate puts it on a pull request (see
:mod:`~sbx_omnigent.runner.plan_approval.plan_pull`) and holds the run
until the approver approves it there, which an agent cannot do (see
:mod:`~sbx_omnigent.runner.plan_approval.github_review`).

That holds only while no token the runner holds acts as the approver,
so the runner refuses to start when its publish token does (see
:mod:`~sbx_omnigent.runner.plan_approval.approver_token`).

The gate hands back where the approval is, for the run state; a
resumed run that builds on a finished plan has the gate check that
approval on GitHub again (see
:mod:`~sbx_omnigent.runner.plan_approval.resumed`).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Protocol

import click

from sbx_omnigent.runner.errors import PipelineRunError
from sbx_omnigent.runner.plan_approval.approved import (
    ApprovedPlan,
    ChangesAsked,
)
from sbx_omnigent.runner.plan_approval.github_review import Review
from sbx_omnigent.runner.plan_approval.plan_pull import Proposal
from sbx_omnigent.runner.status import RunStatus


class _Pull(Protocol):
    """The plan pull request (see :class:`PlanPull`)."""

    def propose(
        self,
        stage_id: str,
        plan_path: str,
        plan: str,
        *,
        accepted: Sequence[str] = (),
    ) -> Proposal:
        """:returns: The plan, committed and on its pull request."""
        ...

    def wait(self, proposal: Proposal, plan: str) -> Review:
        """:returns: The approving review."""
        ...

    def close(self, proposal: Proposal, review: Review) -> None:
        """Close the pull request once its approval is taken."""
        ...


class _Check(Protocol):
    """Reads a recorded approval back (see :class:`ApprovalCheck`)."""

    def why_not(
        self, approved: ApprovedPlan, plan_path: str, plan: str
    ) -> str | None:
        """:returns: ``None`` while it approves *plan*; else why not."""
        ...


class _Notices(Protocol):
    """Where the person in the planner session is told."""

    def post_notice(
        self, session_id: str, headline: str, details: str = ''
    ) -> bool:
        """:returns: Whether the notice was posted."""
        ...


class GitHubGate:
    """
    Holds a final plan until it is approved on GitHub.

    :param pull: The plan pull request.
    :param approver: The numeric GitHub user id whose approval counts.
    :param check: Reads a recorded approval back, on a resume.
    :param sessions: Posts notices to the planner session.
    :param status: The run's status record.
    :param echo: Where the run's console lines go.
    """

    def __init__(
        self,
        pull: _Pull,
        *,
        approver: int,
        check: _Check,
        sessions: _Notices,
        status: RunStatus,
        echo: Callable[[str], None] = click.echo,
    ) -> None:
        self._pull = pull
        self._approver = approver
        self._check = check
        self._sessions = sessions
        self._status = status
        self._echo = echo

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
        Put the final plan on its pull request and wait for approval.

        There is no time limit, as with any plan approval. A request
        for changes ends the wait too, with the pull request left open
        for the changed plan.

        :param session: The planner session, told where to approve.
        :param key: The plan's name in its branch: the planner stage,
            or ``<module>-<stage>`` in a per-module campaign.
        :param plan_path: Where the plan goes in the repository.
        :param plan: The final plan.
        :param accepted: Disputes the plan was accepted over.
        :returns: Where the approval is, once approved; on a request
            for changes, what the approver wrote with it.
        :raises KeyboardInterrupt: On Ctrl-C while waiting.
        :raises click.ClickException: When git or GitHub fails while
            the plan is put on its pull request.
        """
        proposal = self._pull.propose(
            key, plan_path, plan, accepted=accepted
        )
        self._status.awaiting_review(session, proposal.url)
        self._echo(
            f'[plan] {key}: the plan is final; the build starts once it '
            f'is approved on GitHub: {proposal.url}'
        )
        self._sessions.post_notice(
            session,
            'Approve the plan on GitHub to start the build',
            f'{proposal.url}\n\nOpen it, choose Review changes, then '
            f'Approve. To change the plan, choose Request changes there '
            f'and say what: planning reopens here. A typed approval does '
            f'not start the build in this run.',
        )
        try:
            review = self._pull.wait(proposal, plan)
        finally:
            self._status.approval_ended()
        if review.state == 'CHANGES_REQUESTED':
            self._echo(
                f'[plan] {key}: changes requested in {review.html_url}; '
                f'planning reopens in the planner session.'
            )
            self._sessions.post_notice(
                session,
                'Changes requested on GitHub: settle them with the planner',
                f'{review.html_url}\n\nWhen the plan is right, reply '
                f'APPROVED here; the changed plan then goes onto the same '
                f'pull request for a new approval.',
            )
            return ChangesAsked(review.body)
        self._echo(f'[plan] {key}: approved in {review.html_url}')
        self._sessions.post_notice(
            session,
            'Approved on GitHub: the build starts',
            review.html_url,
        )
        self._pull.close(proposal, review)
        return ApprovedPlan(
            review=review.id,
            url=review.html_url,
            pull=proposal.number,
            commit=proposal.commit,
            approver=self._approver,
        )

    def confirm(
        self, key: str, approved: ApprovedPlan, plan_path: str, plan: str
    ) -> None:
        """
        Refuse a resumed *plan* that its approval no longer approves.

        :param key: The plan's name: its stage, or ``<module>-<stage>``.
        :param approved: Its approval, as the run state recorded it.
        :param plan_path: Where the plan sits in the repository.
        :param plan: The plan the resumed run would build on.
        :raises PipelineRunError: When the approval was another
            account's, or GitHub no longer shows it approving *plan*.
        """
        if approved.approver != self._approver:
            raise PipelineRunError(
                f'cannot resume: the plan of {key} was approved by GitHub '
                f'user {approved.approver}, not {self._approver}, the '
                f'approver this run names. Start a fresh run.'
            )
        reason = self._check.why_not(approved, plan_path, plan)
        if reason is not None:
            raise PipelineRunError(
                f'cannot resume: the approval of the plan of {key} '
                f'({approved.url}) does not hold: {reason}. Start a '
                f'fresh run.'
            )
        self._echo(
            f'[resume] {key}: its plan is still approved in {approved.url}'
        )
