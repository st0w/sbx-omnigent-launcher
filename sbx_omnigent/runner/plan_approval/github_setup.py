"""
The command's choice of plan approval, and the GitHub gate it builds.

``--plan-approval github`` needs ``--plan-approver``, a publish target
on GitHub, and a publish token that does not act as the approver (see
:mod:`~sbx_omnigent.runner.plan_approval.github_gate`). Each is refused
here, before any VM is started.
"""

from __future__ import annotations

from collections.abc import Callable

import click

from sbx_omnigent.github_commands import github_slug
from sbx_omnigent.runner.plan_approval.github_gate import (
    GitHubGate,
    refuse_approver_token,
)
from sbx_omnigent.runner.plan_approval.plan_pull import PlanPull
from sbx_omnigent.runner.status import RunStatus
from sbx_omnigent.swarm_session import SwarmSessionClient
from sbx_omnigent.worktrees import WorktreeManager


def check_plan_approval(
    mode: str, approver: int | None, *, interactive: bool
) -> None:
    """
    Refuse plan-approval flags that do not go together.

    :param mode: ``--plan-approval``.
    :param approver: ``--plan-approver``.
    :param interactive: Whether a plan is approved at all.
    :raises click.UsageError: When they do not go together.
    """
    if not interactive and mode != 'session':
        raise click.UsageError(
            f'--no-interactive-plan approves no plan, so it cannot be '
            f'combined with --plan-approval {mode}'
        )
    if (mode == 'github') != (approver is not None):
        raise click.UsageError(
            '--plan-approval github and --plan-approver go together: the '
            'approver is whose GitHub review starts the build'
        )


def refuse_github_target(
    approver: int | None,
    *,
    repo_url: str,
    manager: Callable[[], WorktreeManager],
) -> None:
    """
    With an approver, refuse a target or token the approval cannot use.

    :param approver: ``--plan-approver``, or ``None`` for none.
    :param repo_url: Where the plan's pull request is opened.
    :param manager: Builds the run's git manager, which runs commands
        with the publish token.
    :raises click.ClickException: When *repo_url* is not on GitHub,
        or the publish token acts as the approver or cannot be read.
    """
    if approver is None:
        return
    github_slug(repo_url)
    refuse_approver_token(manager().run_publish, approver)


def github_gate(
    approver: int | None,
    manager: WorktreeManager,
    *,
    run_id: str,
    repo_url: str,
    base_branch: str | None,
    client: SwarmSessionClient,
    status: RunStatus,
) -> GitHubGate | None:
    """
    The gate on GitHub a final plan waits at, with an approver.

    :param approver: ``--plan-approver``, or ``None`` for no gate.
    :param manager: The run's git manager.
    :param run_id: The run id.
    :param repo_url: Where the plan's pull request is opened.
    :param base_branch: The branch the plan is cut from.
    :param client: Posts notices to the planner session.
    :param status: The run's status record.
    :returns: The gate, or ``None`` without an approver.
    """
    if approver is None:
        return None
    pull = PlanPull(
        manager,
        run_id=run_id,
        repo_url=repo_url,
        base_branch=base_branch,
        approver=approver,
    )
    return GitHubGate(pull, sessions=client, status=status)
