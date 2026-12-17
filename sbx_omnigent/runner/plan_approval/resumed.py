"""
A resumed run checks its plans' approvals on GitHub again.

A run resumed after its planning finished does not plan again: it
builds on the plan its state saved. With ``--plan-approval github``
that plan must still be the one the approver approved, so before any
VM the resume reads the approval the state points at (see
:mod:`~sbx_omnigent.runner.plan_approval.approved`) back from GitHub.
A plan with no approval recorded is refused: it was planned in another
mode, or by a launcher that did not record one. Start a fresh run.

Only plans still to be built are checked: a published module's plan
has shipped.
"""

from __future__ import annotations

import urllib.parse
from collections.abc import Callable, Mapping
from dataclasses import dataclass

import click

from sbx_omnigent.pipeline.model import PipelineConfig
from sbx_omnigent.runner.errors import PipelineRunError
from sbx_omnigent.runner.paths import chunk_plan_path
from sbx_omnigent.runner.plan_approval.approved import ApprovedPlan
from sbx_omnigent.runner.plan_approval.github_review import (
    parse_plan_file,
    parse_reviews,
    still_approved,
)
from sbx_omnigent.runner.plan_approval.source import FinalGate
from sbx_omnigent.runner.records.results import NodeResult
from sbx_omnigent.runner.stage_kinds import is_planner


@dataclass(frozen=True)
class ResumedPlan:
    """
    A finished plan a resumed run would build on.

    :param key: Its planner's node: the stage, or ``<module>-<stage>``.
    :param path: Where the plan sits in the repository.
    """

    key: str
    path: str


class ApprovalCheck:
    """
    Reads a recorded approval back from GitHub.

    :param run_publish: Runs a command with the publish token.
    :param slug: The repository, as ``owner/name``.
    """

    def __init__(
        self, run_publish: Callable[[list[str]], str], *, slug: str
    ) -> None:
        self._run_publish = run_publish
        self._slug = slug

    def why_not(
        self, approved: ApprovedPlan, plan_path: str, plan: str
    ) -> str | None:
        """
        Why *approved* no longer approves *plan*, if it does not.

        :param approved: The approval, as recorded.
        :param plan_path: Where the plan sits in the repository.
        :param plan: The plan the resumed run would build on.
        :returns: ``None`` when it still does; else why not.
        """
        base = f'repos/{self._slug}'
        path = urllib.parse.quote(plan_path)
        try:
            reviews = parse_reviews(self._run_publish([
                'gh', 'api', '--paginate', '--jq', '.[]',
                f'{base}/pulls/{approved.pull}/reviews',
            ]))
            plan_file = parse_plan_file(self._run_publish([
                'gh', 'api', f'{base}/contents/{path}?ref={approved.commit}',
            ]))
        except click.ClickException as exc:
            return f'GitHub could not be read: {exc.format_message()}'
        if reviews is None:
            return 'GitHub answered in a shape this runner cannot read'
        return still_approved(
            reviews=reviews,
            plan_file=plan_file,
            review=approved.review,
            approver=approved.approver,
            commit=approved.commit,
            plan=plan,
        )


def resumed_plans(
    config: PipelineConfig,
    *,
    completed: set[str],
    published: set[str],
) -> list[ResumedPlan]:
    """
    The finished plans a resumed run would build on.

    :param config: The parsed pipeline.
    :param completed: The nodes that finished.
    :param published: The modules already published.
    :returns: Each planner node that finished, in a per-module
        campaign only for modules not yet published.
    """
    found: list[ResumedPlan] = []
    for stage in config.stages:
        if not is_planner(stage, config):
            continue
        if not config.subtasks:
            if stage.id in completed:
                found.append(
                    ResumedPlan(stage.id, chunk_plan_path(config, None))
                )
            continue
        for module in config.subtasks:
            key = f'{module.id}-{stage.id}'
            if key in completed and module.id not in published:
                found.append(
                    ResumedPlan(key, chunk_plan_path(config, module))
                )
    return found


def confirm_resumed(
    gate: FinalGate,
    plans: list[ResumedPlan],
    *,
    approvals: Mapping[str, ApprovedPlan],
    nodes: Mapping[str, NodeResult],
) -> None:
    """
    Refuse to resume unless each finished plan is still approved.

    :param gate: The final gate.
    :param plans: The finished plans the run would build on.
    :param approvals: Each plan's approval, as recorded, by its key.
    :param nodes: The run's finished nodes, whose output is the plan.
    :raises PipelineRunError: When a plan has no approval recorded,
        or its approval does not approve it any more.
    """
    for resumed in plans:
        approved = approvals.get(resumed.key)
        node = nodes.get(resumed.key)
        if approved is None or node is None:
            raise PipelineRunError(
                f'cannot resume with --plan-approval github: the plan '
                f'of {resumed.key} has no approval on GitHub recorded, '
                f'so it was not approved there. Start a fresh run.'
            )
        gate.confirm(resumed.key, approved, resumed.path, node.output)
