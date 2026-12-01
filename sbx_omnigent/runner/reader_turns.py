"""What a reader is told: a planner's design turn, or a reader's task.

A planner is asked to PLAN the feature, in prose, not handed the task
as a build directive. Every other reader gets the task and the designs
upstream of it.
"""

from __future__ import annotations

from sbx_omnigent.pipeline.model import PipelineStage
from sbx_omnigent.runner.briefing import Briefing
from sbx_omnigent.runner.context import RunContext
from sbx_omnigent.runner.ledger import DecisionLedger
from sbx_omnigent.runner.progress import RunProgress
from sbx_omnigent.runner.prompts.plans import plan_ending
from sbx_omnigent.runner.stage_kinds import is_planner


class ReaderTurns:
    """
    Compose a reader's turn.

    :param ctx: The run.
    :param progress: The module being planned, in a campaign.
    :param briefing: The task block, module table and upstream designs.
    :param ledger: The decisions earlier modules settled.
    :param interactive: Whether a human is in the planner's session to
        answer its questions and approve the plan.
    """

    def __init__(
        self,
        ctx: RunContext,
        *,
        progress: RunProgress,
        briefing: Briefing,
        ledger: DecisionLedger,
        interactive: bool,
    ) -> None:
        self.ctx = ctx
        self._progress = progress
        self._briefing = briefing
        self._ledger = ledger
        self._interactive = interactive

    def instruction(self, stage: PipelineStage) -> str:
        """
        The turn a reader is driven with.

        A planner must be told to PLAN the feature, not handed the raw
        "Task: add <feature>" implementation directive — else the
        concrete build instruction overrides its plan-only role prompt
        and it tries to implement (or hunt for a writable path).

        :param stage: The reader stage.
        :returns: The turn text.
        """
        if is_planner(stage, self.ctx.config):
            return self._planner(stage)
        ctx = self._briefing.reader_context(stage)
        return self._briefing.task_block() + (f'\n\n{ctx}' if ctx else '')

    def _planner(self, stage: PipelineStage) -> str:
        """
        Frame a planner node's turn as producing a design plan.

        Describes the feature to PLAN rather than telling the agent to
        build it, so the concrete instruction agrees with the plan-only
        role prompt: design in prose, implement nothing, write nothing.
        Kept terse: the ``planner`` template carries the full role
        rules.

        With a human in the session, the turn also says what the plan
        must end with (:func:`plan_ending`). What the human approves is
        the planner's last message, kept as written, so it has to hold
        that ending already; it used to be asked for only in a rewrite
        after the approval.

        :param stage: The planner stage.
        :returns: The turn text.
        """
        sub = self._progress.active_subtask
        if sub is not None:
            # Per-module planner: design THIS module against the frozen
            # prior modules already in the worktree. The task text is
            # the shared brief (context); the module row is the scope.
            ledger = self._ledger.planner_block(self._progress.subtasks)
            instr = (
                'Produce a DESIGN PLAN (prose only — do NOT write code, '
                'files, or commands; your role prompt has the full '
                'rules). If ambiguous, end with a QUESTIONS: block.\n\n'
                f'Module to design: [{sub.id}] {sub.title}\n\n'
                'The full module sequence for this component, yours '
                'marked with an arrow. Every other row is designed and '
                'built in its OWN run — do not design, implement, or '
                'pull their scope into yours:\n'
                f'{self._briefing.module_table(sub)}\n\n'
                + (
                    'This is the FIRST module of this run: no '
                    'earlier module of this run has been built, so '
                    'design from the brief rather than looking for '
                    'artifacts of the modules below. Anything already '
                    'committed in your worktree is earlier, separate '
                    'work — treat it as a fixed contract, and a '
                    'genuine need to change it is a halt-and-escalate '
                    'to the human, never a silent edit.'
                    if self._progress.active_is_first
                    else 'The artifacts from prior modules are already '
                    'implemented and FROZEN in your worktree — design '
                    'against them as fixed contracts; a genuine need to '
                    'change a frozen artifact is a halt-and-escalate to '
                    'the human, never a silent edit. Each earlier '
                    "module's approved design is committed under "
                    '`docs/plans/` in your worktree; read the ones your '
                    'module builds on.'
                )
                + (
                    ''
                    if not ledger
                    else '\n\nDecisions earlier modules already settled '
                    'with the human. These are BINDING — design against '
                    'them and do NOT re-open or re-ask them:\n'
                    f'{ledger}'
                )
                + '\n\nProject brief (shared context):\n'
                f'{self.ctx.config.task}'
            )
        else:
            instr = (
                'Produce a DESIGN PLAN (prose only — do NOT write code, '
                'files, or commands; your role prompt has the full '
                'rules). If ambiguous, end with a QUESTIONS: block.\n\n'
                f'Feature to plan:\n{self.ctx.config.task}'
            )
        if self.ctx.config.acceptance:
            instr += (
                '\n\nAcceptance contract (satisfy every clause):\n'
                f'{self.ctx.config.acceptance}'
            )
        instr += (
            '\n\nYour VM deliberately has NO project toolchain, and you do '
            'not need one: you are designing, not building. Do NOT install '
            'a compiler, package manager, or database, and do not try to '
            'build, run, or test anything — read the existing sources, '
            'docs, and plans as TEXT. A missing tool is expected here, '
            'never a problem for you to solve.'
        )
        if self._interactive:
            instr += (
                '\n\nA human reviewer is in this session and answers your '
                'questions — ask what you need, then invite them to reply '
                '"APPROVED" to release the plan. What they approve is your '
                'last message, kept exactly as written: when you invite '
                'the approval, make that message the complete plan, '
                'ending as follows.'
                + plan_ending(self._progress.active_subtask)
            )
        ctx = self._briefing.reader_context(stage)
        if ctx:
            instr += f'\n\n{ctx}'
        return instr
