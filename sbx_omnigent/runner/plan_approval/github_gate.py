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
so the runner refuses to start when its publish token does.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from typing import Protocol

import click

from sbx_omnigent.runner.plan_approval.github_review import Review
from sbx_omnigent.runner.plan_approval.plan_pull import Proposal
from sbx_omnigent.runner.status import RunStatus

#: A GitHub user id, as ``gh api user --jq .id`` prints it.
_USER_ID = re.compile(r'[1-9][0-9]*')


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
    :param sessions: Posts notices to the planner session.
    :param status: The run's status record.
    :param echo: Where the run's console lines go.
    """

    def __init__(
        self,
        pull: _Pull,
        *,
        sessions: _Notices,
        status: RunStatus,
        echo: Callable[[str], None] = click.echo,
    ) -> None:
        self._pull = pull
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
    ) -> str | None:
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
        :returns: ``None`` once approved; on a request for changes,
            what the approver wrote with it (``''`` for nothing).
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
            return review.body
        self._echo(f'[plan] {key}: approved in {review.html_url}')
        self._sessions.post_notice(
            session,
            'Approved on GitHub: the build starts',
            review.html_url,
        )
        self._pull.close(proposal, review)
        return None


def refuse_approver_token(
    run_publish: Callable[[list[str]], str], approver: int
) -> None:
    """
    Refuse a publish token that acts as the plan's approver.

    Its holder could approve the plan as the approver, and the runner
    could not tell. Asked of GitHub before anything else starts, so the
    refusal costs seconds.

    :param run_publish: Runs a command with the publish token.
    :param approver: The approver's numeric GitHub user id.
    :raises click.ClickException: When the token acts as the approver,
        or whose it is cannot be read.
    """
    try:
        answer = run_publish(['gh', 'api', 'user', '--jq', '.id']).strip()
    except click.ClickException as exc:
        raise click.ClickException(
            f'cannot tell which GitHub account the publish token acts '
            f'as, so a plan approval could not be trusted: '
            f'{exc.format_message()}'
        ) from None
    if not _USER_ID.fullmatch(answer):
        raise click.ClickException(
            'cannot tell which GitHub account the publish token acts as: '
            'GitHub answered in a shape this runner cannot read'
        )
    if int(answer) == approver:
        raise click.ClickException(
            f'the publish token acts as the plan approver (GitHub user '
            f'{approver}): anything holding it could approve the plan '
            f'as them. Publish with a token of another account.'
        )
