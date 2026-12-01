"""What a reviewer is told: the contract, and what its verdict covers.

An implementation's reviewers judge the working tree against the whole
contract, bounded by the increment in a campaign. A refactor's
reviewers judge the change alone: whether it kept behaviour, and
whether it made the code better.
"""

from __future__ import annotations

import click

from sbx_omnigent import pipeline
from sbx_omnigent.runner.briefing import Briefing
from sbx_omnigent.runner.context import RunContext
from sbx_omnigent.runner.errors import PipelineRunError
from sbx_omnigent.runner.ledger import DecisionLedger
from sbx_omnigent.runner.lineage import review_target, seed_ref
from sbx_omnigent.runner.progress import RunProgress
from sbx_omnigent.runner.prompts.plan_of_record import FOR_REVIEW, plan_block
from sbx_omnigent.runner.prompts.review import (
    _ENVIRONMENT_ASK,
    _FINDINGS_ASK,
    _REVIEW_DISPUTE,
    _REVIEW_MOUNT,
    _REVIEW_NOT_THE_GATE,
    _REVIEW_NOT_WEIGHTED,
    _REVIEW_VERDICT_LINE,
    _REVIEW_VERIFY,
)
from sbx_omnigent.runner.stage_kinds import is_refactor
from sbx_omnigent.runner.writer_policy import WriterPolicy


class ReviewTurns:
    """
    Compose a reviewer's turn.

    :param ctx: The run.
    :param progress: The run's progress: the active increment, which
        bounds the verdict, and the increments the rulings cover.
    :param briefing: The task block and module preamble.
    :param ledger: The human's standing rulings, which every reviewer
        is shown.
    :param policy: The files a writer may not touch, which every
        reviewer is told to check.
    """

    def __init__(
        self,
        ctx: RunContext,
        *,
        progress: RunProgress,
        briefing: Briefing,
        ledger: DecisionLedger,
        policy: WriterPolicy,
    ) -> None:
        self.ctx = ctx
        self._progress = progress
        self._briefing = briefing
        self._ledger = ledger
        self._policy = policy

    def instruction(self, stage: pipeline.PipelineStage) -> str:
        """
        A reviewer's turn, framed by what it reviews.

        :param stage: The review stage about to run.
        :returns: The full instruction for one of its reviewers.
        """
        # A refactor review asks a DIFFERENT question from an
        # implementation review, and asking the implementation one
        # cost a whole campaign. See :meth:`refactor`.
        if self._reviews_a_refactor(stage):
            return self.refactor(stage)
        # Only inside a campaign: on a flat run there is no increment
        # list, so this would point at a "plan above" that is not there
        # — a dangling reference is worse than saying nothing.
        later = (
            ', or BELONGING TO A LATER INCREMENT of the plan above'
            if self._progress.active_subtask is not None
            else ''
        )
        return (
            self._briefing.task_block()
            + plan_block(self._briefing.approved_plan(), FOR_REVIEW)
            + _REVIEW_MOUNT
            + '\n\nReview the working tree in your mount against this '
            'contract.'
            + _REVIEW_VERIFY
            + _REVIEW_NOT_THE_GATE
            + _REVIEW_NOT_WEIGHTED.format(later=later)
            + self._scope_block()
            + self._ledger.rulings_block(self._progress.subtasks)
            + _FINDINGS_ASK
            + _ENVIRONMENT_ASK
            + self._policy.guarded_block(stage)
            + _REVIEW_DISPUTE
            + _REVIEW_VERDICT_LINE
        )

    def _reviews_a_refactor(self, stage: pipeline.PipelineStage) -> bool:
        """
        Whether this review stage's target is the shipped refactorer.

        :param stage: The review stage about to run.
        :returns: ``True`` when the reviewed node is a refactor node.
        """
        # Deliberately total: this only SELECTS framing, so a target
        # that cannot be resolved yet degrades to the implementation
        # instruction rather than killing the turn.
        try:
            target = review_target(stage, self.ctx.nodes)
        except PipelineRunError:
            return False
        target_stage = self.ctx.stage_by_id.get(target)
        return target_stage is not None and is_refactor(
            target_stage, self.ctx.config
        )

    def refactor(
        self, stage: pipeline.PipelineStage
    ) -> str:
        """
        Ask a refactor's reviewers the question a refactor answers.

        Every review stage used to receive one instruction: the whole
        task, the whole acceptance contract, and "review the working
        tree against this contract". For an implementation review that
        is right — the writer produced the tree, so the tree IS the
        change. For a REFACTOR review it is wrong twice over. The
        refactor changed a fraction of the tree, and whether the
        implementation satisfies the contract was already asked and
        answered, by consensus, at the implementation's own review.

        Asking it again, every round, against the whole tree, is what
        made a campaign unable to finish. Observed live on
        `ingestion-m2-5`: reviewers returned a BLOCKING verdict in
        every one of thirteen rounds, and the findings never repeated
        because they were never the same defect twice — each round
        re-read 7,900 lines against a 28,000-character brief and found
        the next real thing. Three of the last seven named code that
        did not exist when the judge picked the winner: they were
        defects in the REPAIRS, which is a loop that generates its own
        work. Each functional finding reached the one writer left
        after the judge, which can only close a functional defect by
        adding surface, and new surface is what the next round finds.

        So this instruction names the DIFF as the subject and says
        what a refactor is for. A defect on both sides of the diff is
        pre-existing: real, worth recording, not this gate's business.
        The changed files are listed from the host rather than left to
        the reviewer to derive, the same way guarded files are, so the
        scope is a fact rather than an act of good faith.

        :param stage: The review stage about to run.
        :returns: The full instruction for a refactor reviewer.
        """
        target = review_target(stage, self.ctx.nodes)
        changed = self._changed_files(target)
        listed = (
            '\n\nThe files this refactor touched:\n'
            + '\n'.join(f'  - {path}' for path in changed)
            if changed
            else ''
        )
        return (
            f'{self._briefing.chunk_preamble()}'
            'You are reviewing a REFACTOR. A complete implementation of '
            'this increment was reviewed on its own merits and APPROVED '
            'by consensus before it reached this stage; a separate '
            'writer has since cleaned it up without being permitted to '
            'change what it does.'
            + _REVIEW_MOUNT
            + listed
            + '\n\nYOUR SUBJECT IS THE CHANGE, NOT THE TREE. Compare '
            'the refactored code against what it replaced, side by '
            'side, and answer two questions only:\n'
            '  1. Is it functionally IDENTICAL — the same outputs for '
            'the same inputs, the same errors for the same failures, '
            'the same order, the same effects?\n'
            '  2. Is it BETTER — simpler, clearer, less duplicated, '
            'less complex, more efficient, easier to audit?\n\n'
            'A NO to the first is BLOCKING: behaviour moved, and that '
            'is the one thing a refactor may not do. A NO to the '
            'second is BLOCKING only if the change made the code '
            'WORSE; a refactor that improves little is not a defect.'
            + '\n\nYou are NOT assessing whether the implementation '
            'meets the plan, is feature-complete, or is well designed. '
            'That verdict was already returned upstream and is not '
            'yours to revisit. A defect that is present IDENTICALLY on '
            'both sides of this diff is PRE-EXISTING: it is not '
            'something this refactor did, it does not belong in your '
            'verdict, and blocking on it stops a release for a fault '
            'the change under review did not introduce. Record it in '
            'the NON-BLOCKING list, where the triage stage downstream '
            'will check it against the shipping code. That list is '
            'read; nothing you put there is lost.'
            + plan_block(self._briefing.approved_plan(), FOR_REVIEW)
            + _REVIEW_VERIFY
            + _REVIEW_NOT_THE_GATE
            + _REVIEW_NOT_WEIGHTED.format(later='')
            + self._ledger.rulings_block(self._progress.subtasks)
            + _FINDINGS_ASK
            + _ENVIRONMENT_ASK
            + self._policy.guarded_block(stage)
            + _REVIEW_DISPUTE
            + _REVIEW_VERDICT_LINE
        )

    def _changed_files(self, target: str) -> list[str]:
        """
        The files a node changed against the branch it was cut from.

        Computed on the HOST, like :meth:`WriterPolicy.guarded_block`,
        so a reviewer is handed the scope rather than asked to derive
        it from refs its own clone may not carry.

        :param target: The writer node whose diff is wanted.
        :returns: Sorted repo-relative paths, or ``[]`` if undecidable.
        """
        target_stage = self.ctx.stage_by_id.get(target)
        if target_stage is None:
            return []
        try:
            return sorted(
                self.ctx.worktrees.node_diff_files(
                    self.ctx.run_id, target,
                    against=seed_ref(self.ctx, target_stage),
                )
            )
        except click.ClickException:
            # Never fail a review on a git hiccup; the reviewer still
            # has the tree and the rest of its instruction.
            return []

    def _scope_block(self) -> str:
        """
        Tell a reviewer that the increment bounds its verdict.

        Only on a campaign run: outside one there is no increment and
        the whole brief really is this branch's job.

        Both halves are load-bearing. Without the first a reviewer
        blocks on a later increment's work and the writer, for whom a
        blocking finding is not optional, implements it — reviewed
        against the wrong contract, and inherited unplanned by the
        increment that owns it. Without the second, "that file belongs
        to a later increment" becomes a shield for something this change
        actually broke.

        :returns: The paragraph, or ``''`` outside a campaign.
        """
        if self._progress.active_subtask is None:
            return ''
        return (
            '\n\nScope is part of the contract, and it cuts both ways. '
            'The Task above is the whole plan; your verdict covers ONLY '
            'the marked increment. A requirement another increment owns '
            "is not this branch's debt — name it in the NON-BLOCKING "
            'list with the increment it belongs to, and do not hold the '
            'gate for it. But a defect this increment INTRODUCED is '
            'yours to block on wherever it lives in the tree: "that file '
            'belongs to a later increment" is not a shield for something '
            'this change broke. If you cannot tell which, say so and '
            'block — an honest uncertainty is worth a round.'
        )
