"""What a writer is told: its first turn, and each fix turn after.

A writer's turn is framed by its role. A test writer is asked for a
failing suite, a refactorer for behaviour-preserving cleanup, and every
other writer for the implementation. A fix turn relays the blocking
findings, and restates the contract of the two writers whose findings
routinely ask for work they are forbidden to do.
"""

from __future__ import annotations

from sbx_omnigent import pipeline
from sbx_omnigent.runner.briefing import Briefing
from sbx_omnigent.runner.context import RunContext
from sbx_omnigent.runner.lineage import seed_from
from sbx_omnigent.runner.progress import RunProgress
from sbx_omnigent.runner.prompts.environment import setup_block
from sbx_omnigent.runner.prompts.writer import (
    _DISPOSABLE_VM,
    _FIX_MUST_VERIFY,
    _FIX_NO_WEAKENING,
    _FROZEN_TESTS_CONTRACT,
    _UNATTENDED,
    _WRITER_BUILD,
)
from sbx_omnigent.runner.stage_kinds import is_refactor, is_test_writer


def refactor_contract() -> str:
    """
    The refactor contract, in the words that bound it.

    Held apart from :meth:`WriterTurns.first`'s refactor framing
    because it must be repeated on EVERY turn, not stated once. A
    loop-back drives the writer with reviewer findings alone and leans
    on session history to carry the framing — and after a resume there
    is no history to lean on, because the node is re-attached to its
    worktree with a FRESH session. Observed live: a campaign resumed
    five times, and every fix turn after the first arrived as a bare
    list of blocking findings. The agent kept its role prompt and lost
    the one paragraph saying which of those findings were its to close.

    :returns: The contract paragraph.
    """
    return (
        'You are REFACTORING. Your job is to make working code '
        'better at producing THE SAME OUTPUTS FROM THE SAME '
        'INPUTS: simpler, with lower cyclomatic complexity and '
        'less duplication; clearer to read; cheaper to run; easier '
        'to audit and maintain. That is the whole job.\n\n'
        'You may NOT change behaviour, the public API, or the '
        'feature set. No new features, no new modules, no bug '
        '"fixes" that alter results, no scope beyond cleanup. You '
        'are not responsible for whether the implementation '
        'satisfies its plan, is complete, or is well designed — '
        'that was settled before this code reached you, by agents '
        'whose job it was. Every existing test must still pass: '
        'run them, keep them green, and do not weaken, skip, '
        'delete or rewrite one.'
    )


class WriterTurns:
    """
    Compose a writer's turns.

    :param ctx: The run.
    :param progress: The run's progress: whether a campaign increment
        is active, which decides whether a finding may be deferred.
    :param briefing: The task block and context every turn carries.
    """

    def __init__(
        self,
        ctx: RunContext,
        *,
        progress: RunProgress,
        briefing: Briefing,
    ) -> None:
        self.ctx = ctx
        self._progress = progress
        self._briefing = briefing

    def first(self, stage: pipeline.PipelineStage) -> str:
        """
        A writer's first turn, framed by its role.

        :param stage: The writer stage.
        :returns: The instruction text.
        """
        config = self.ctx.config
        # A test-writer IS a writer node, but its turn must be framed as
        # "write tests for this task", NOT the raw implementation task —
        # else the concrete "Task: add <feature>" directive overrides
        # its write-tests-only role prompt and it builds the feature.
        if is_test_writer(stage, config):
            return self._test_writer(stage)
        # A refactor node is a writer seeded from the judge's winner;
        # its turn is "clean up this working code", NOT "implement the
        # feature" — same role-framing reason as the test writer.
        if is_refactor(stage, config):
            return self._refactor(stage)
        instr = f'{self._briefing.task_block()}\n\n{_WRITER_BUILD}'
        ctx = self._briefing.reader_context(stage)
        if ctx:
            instr += f'\n\n{ctx}'
        if self._has_upstream_tests(stage):
            instr += (
                '\n\nA failing test suite has already been written for '
                'you in this worktree and is the BINDING CONTRACT: make '
                'every test pass without weakening, skipping, or deleting '
                'any test. Any design plan above is guidance for how to '
                'structure your implementation — follow it, but if it '
                'ever conflicts with the tests, the TESTS win.'
            )
        return instr

    def fix(self, stage: pipeline.PipelineStage, findings: str) -> str:
        """
        The turn handed to a writer whose review blocked.

        A loop-back reuses the writer's session so its fix turn keeps
        the prior review context — but a RESUMED run re-attaches the
        node to a fresh session, so there is no history to keep. A
        refactorer therefore has its contract restated on every fix
        turn rather than once: it is the one writer whose findings
        routinely ask for work it is forbidden to do, so the turn that
        relays them is exactly the turn that must also say so. The tests
        stage is the other such writer, and a fix turn is exactly when
        it decides what to assert, so it gets its contract too.

        :param stage: The writer stage being re-driven.
        :param findings: The blocking reviewers' reports.
        :returns: The instruction text.
        """
        turn = self.fix_body(findings)
        if is_refactor(stage, self.ctx.config):
            turn = f'{refactor_contract()}\n\n{turn}'
        if is_test_writer(stage, self.ctx.config):
            turn = f'{_FROZEN_TESTS_CONTRACT}\n\n{turn}'
        return turn

    def fix_body(self, findings: str) -> str:
        """
        A fix turn without any writer's contract.

        Carries the environment note as well as the findings: this turn
        is frequently the FIRST one a re-attached session ever sees, in
        a VM that has never had a toolchain installed. See
        :data:`~sbx_omnigent.runner.prompts.writer._FIX_MUST_VERIFY`.

        :param findings: The blocking reviewers' reports.
        :returns: The instruction text.
        """
        return (
            'The reviewers reported BLOCKING issues. Address every one, '
            f'then stop.\n\n{findings}\n\n{self._defer_block()}'
            f'{_FIX_NO_WEAKENING}\n\n'
            f'{_FIX_MUST_VERIFY}\n\n{_UNATTENDED}\n\n{_DISPOSABLE_VM}'
            f'\n\n{_WRITER_BUILD}'
            + setup_block(self.ctx.config)
        )

    def _test_writer(self, stage: pipeline.PipelineStage) -> str:
        """
        Frame a test-writer node's turn as writing a failing test suite.

        The turn describes the feature to TEST rather than telling the
        agent to build it, so the concrete instruction agrees with the
        test-author role prompt: add tests only, do not implement.

        :param stage: The test-writer stage.
        :returns: The first-turn instruction.
        """
        config = self.ctx.config
        instr = (
            f'{self._briefing.chunk_preamble()}'
            'Write a failing TEST SUITE for the feature described below. '
            'A separate implementer will write the production code to make '
            'your tests pass — you must NOT implement the feature yourself '
            'or modify any production code (add test files only).\n\n'
            f'Feature to test:\n{config.task}'
        )
        if config.acceptance:
            instr += (
                '\n\nAcceptance contract (encode every clause as tests):\n'
                f'{config.acceptance}'
            )
        instr += (
            f'\n\n{_FROZEN_TESTS_CONTRACT}'
            f'\n\n{_UNATTENDED}\n\n{_DISPOSABLE_VM}\n\n{_WRITER_BUILD}'
            + setup_block(config)
        )
        ctx = self._briefing.reader_context(stage)
        if ctx:
            instr += f'\n\n{ctx}'
        return instr

    def _refactor(self, stage: pipeline.PipelineStage) -> str:
        """
        Frame a refactor node's turn as behavior-preserving cleanup.

        The winning implementation is already in the node's worktree
        (seeded from the judge). The turn describes the code to CLEAN
        UP — keep behavior, keep tests green, no new features — rather
        than the raw implementation task, so the agent polishes the
        existing code instead of re-implementing from scratch.

        :param stage: The refactor stage being driven.
        :returns: The first-turn instruction.
        """
        config = self.ctx.config
        instr = (
            f'{self._briefing.chunk_preamble()}'
            'A COMPLETE, WORKING implementation (the winning candidate) '
            'is already in your worktree.\n\n'
            f'{refactor_contract()}\n\n'
            'The feature it implements (context only — do NOT '
            f're-implement it):\n{config.task}'
        )
        if config.acceptance:
            instr += (
                '\n\nThe behavior to PRESERVE (acceptance contract):\n'
                f'{config.acceptance}'
            )
        instr += (
            f'\n\n{_UNATTENDED}\n\n{_DISPOSABLE_VM}\n\n{_WRITER_BUILD}'
            + setup_block(config)
        )
        ctx = self._briefing.reader_context(stage)
        if ctx:
            instr += f'\n\n{ctx}'
        return instr

    def _has_upstream_tests(self, stage: pipeline.PipelineStage) -> bool:
        """
        Whether the writer is seeded from the shipped test writer.

        :param stage: The writer stage.
        :returns: ``True`` when its seed's agent is a test writer.
        """
        seed = seed_from(stage, self.ctx.nodes)
        if seed is None:
            return False
        seed_stage = self.ctx.stage_by_id.get(seed)
        return seed_stage is not None and is_test_writer(
            seed_stage, self.ctx.config
        )

    def _defer_block(self) -> str:
        """
        The one way a writer may answer a finding instead of fixing it.

        A blocking finding is otherwise unconditional, so a reviewer
        that asks for a later increment's work leaves the writer no move
        but to build it — which is how `gcp-scope-topology-1` acquired
        service-account pagination during a [topology] fix turn.

        Deliberately narrow: one prescribed form, the owning increment
        named, and nothing silent. The reviewer sees the deferral in the
        next round and can block again if it disagrees, so this shifts
        who must justify the scope call — it does not remove the veto.

        :returns: The paragraph, or ``''`` outside a campaign.
        """
        if self._progress.active_subtask is None:
            return ''
        return (
            'One finding may be answered instead of fixed, and only this '
            'one way: if a finding asks for work the increment list '
            'above assigns to a LATER increment, and this change did not '
            'introduce it, reply with `DEFERRED: [<increment-id>] <one '
            'line>` and leave the code alone. Nothing else counts as '
            'answering a finding — not "out of scope" on its own, not '
            'silence, and not a partial fix. Deferring is on the record '
            'and the reviewer sees it next round; if it disagrees it '
            'will block again and say why. Everything you do NOT defer, '
            'you fix.\n\n'
        )
