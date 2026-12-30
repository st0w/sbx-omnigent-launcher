"""
Which branch a run publishes, and the gate it passes first.

A pipeline names its publish node, or the run publishes the last node
that left a branch. A judge publishes the candidate it selected. A
pipeline with ``verify:`` runs that branch through the pre-publish
gate first (see :class:`~sbx_omnigent.runner.gate.VerifyGate`).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sbx_omnigent.runner.errors import PipelineRunError

if TYPE_CHECKING:
    from collections.abc import Sequence

    from sbx_omnigent.pipeline.model import PipelineStage
    from sbx_omnigent.runner.context import RunContext
    from sbx_omnigent.runner.gate import VerifyGate
    from sbx_omnigent.runner.progress import RunProgress
    from sbx_omnigent.runner.publish import Publisher


class PublishTarget:
    """
    Gates and publishes the branch a run ends on.

    :param ctx: The run's shared context.
    :param progress: Where the run is: its last branch node, plan of
        record and module.
    :param gate: The pre-publish gate.
    :param publisher: Pushes the branch and opens its pull request.
    """

    def __init__(
        self,
        ctx: RunContext,
        *,
        progress: RunProgress,
        gate: VerifyGate,
        publisher: Publisher,
    ) -> None:
        self._ctx = ctx
        self._progress = progress
        self._gate = gate
        self._publisher = publisher

    def verify_winner(
        self, winner: str, stages: Sequence[PipelineStage]
    ) -> None:
        """
        Run the pre-publish gate on *winner* and keep its evidence.

        See :class:`sbx_omnigent.runner.gate.VerifyGate`.

        :param winner: The node whose branch is about to publish.
        :param stages: The stages that ran, in order.
        :raises PipelineRunError: If the gate does not pass.
        """
        outcome = self._gate.check(winner, stages)
        if outcome is not None:
            self._publisher.evidence[winner] = outcome

    def verify_publish_target(
        self, stages: Sequence[PipelineStage]
    ) -> None:
        """
        Run the gate on the branch a single-pass run will publish.

        :param stages: The stages that ran, in order.
        """
        if self._ctx.config.verify is None:
            return
        node_id = self._resolve_publish_node()
        node = self._ctx.nodes.get(node_id) if node_id else None
        if node is None:
            return
        branch_node = node.selected if node.kind == 'judge' else node_id
        if branch_node:
            self.verify_winner(branch_node, stages)

    def publish(self) -> str | None:
        """
        Publish the run's branch, unless the pipeline publishes none.

        :returns: What the publisher printed, or ``None`` when nothing
            was published.
        :raises PipelineRunError: If the publish node never ran.
        """
        if self._ctx.config.publish.mode == 'none':
            return None
        node_id = self._resolve_publish_node()
        if node_id is None:
            return None
        node = self._ctx.nodes.get(node_id)
        if node is None:
            raise PipelineRunError(
                f'publish target {node_id!r} did not run'
            )
        # A judge publishes its selected candidate's branch.
        branch_node = node.selected if node.kind == 'judge' else node_id
        if branch_node is None:
            return None
        return self._publisher.publish_run(
            branch_node,
            plan=self._progress.plan_of_record,
            module=self._progress.active_subtask,
        )

    def _resolve_publish_node(self) -> str | None:
        """:returns: The node whose branch the run publishes, if any."""
        want = self._ctx.config.publish.branch
        if want is not None:
            return want
        return self._progress.last_branch_node
