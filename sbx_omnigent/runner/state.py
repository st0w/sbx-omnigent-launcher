"""The run-state record: what a run cannot rebuild from git.

Node BRANCHES survive a crash on their own — every writer's tree is
committed to the hub. What does not survive is what only ever lived in
memory: which nodes ran, an approved plan of record, a judge's
selection, how far a campaign got. :class:`RunState` holds that,
:func:`encode` writes it as the run advances, and :func:`decode` reads
it back for ``--resume``. The file itself is written and read by
:class:`sbx_omnigent.worktrees.WorktreeManager`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Annotated

from pydantic import AfterValidator, Field, StrictBool, model_validator

from sbx_omnigent import harness_versions
from sbx_omnigent.pipeline.model import Subtask
from sbx_omnigent.runner.errors import PipelineRunError
from sbx_omnigent.runner.parsing.dispositions import Disposition
from sbx_omnigent.runner.plan_approval.approved import ApprovedPlan
from sbx_omnigent.runner.plan_approval.restored import SettledPlan
from sbx_omnigent.runner.plan_approval.versions import PlanVersion
from sbx_omnigent.runner.records.judging import JudgePick
from sbx_omnigent.runner.records.results import _COMMIT_RE, NodeResult
from sbx_omnigent.runner.records.reviews import ReviewRecord
from sbx_omnigent.runner.records.saved import (
    FROM_STATE,
    KEPT,
    Pairs,
    SavedModel,
    Strings,
)

#: Schema version of the run-state file. Bumped when the payload's
#: shape changes, so a reader can refuse state it does not understand
#: rather than resume from a misread one. A key ADDED later does not
#: bump it: its absence restores the old, empty behaviour, so a run
#: already in flight stays resumable.
RUN_STATE_VERSION = 1


@dataclass
class RunState:
    """
    Everything a run cannot rebuild from git.

    :param run_id: The run.
    :param pipeline: The pipeline's name.
    :param plan_of_record: The approved plan, or ``None``.
    :param subtasks: The campaign's modules, in order.
    :param active_subtask: The module in progress, by id. Written for a
        person reading the file; a resume does not restore it, because
        the campaign loop sets it again as it reaches each module.
    :param active_is_first: Whether that module is the first. Written
        and not restored, like *active_subtask*.
    :param completed: Stages that finished.
    :param sessions: Sessions left running, so a resume can dispose of
        their VMs. Never reattached to: a session belongs to a VM a
        later process cannot drive.
    :param decisions: ``(module, text)`` decisions for later modules.
    :param referrals: ``(module, text)`` questions referred to a human.
    :param dispositions: Triage's verdict on each finding, by id.
    :param blocking_claims: Each verified blocking claim, by id.
    :param harness_versions: ``{label: {'runs': cli, 'versions':
        {cli: version}}}``.
    :param completed_chunks: Modules already published.
    :param chunk_publishes: ``{chunk: {'seed': commit, 'pr': url}}``.
    :param reviewed_ok: Writers that cleared a review gate in this run.
    :param reviews: Every reviewer's vote and report.
    :param reader_turns: Each reader's buffered conversation, by node.
    :param plan_history: Each planner's accepted plan versions, by node.
    :param plan_approvals: Where each plan's approval on GitHub is, by
        its planner's node.
    :param plan_settled: Which version of each plan was final, by its
        planner's node.
    :param picks: Each judge's choice.
    :param last_branch_node: The node whose branch publishes by default.
    :param published: Pull request URLs opened so far.
    :param nodes: Completed nodes, by id.
    """

    run_id: str
    pipeline: str
    plan_of_record: str | None = None
    subtasks: list[Subtask] = field(default_factory=list)
    active_subtask: str | None = None
    active_is_first: bool = False
    completed: set[str] = field(default_factory=set)
    sessions: list[str] = field(default_factory=list)
    decisions: list[tuple[str, str]] = field(default_factory=list)
    referrals: list[tuple[str, str]] = field(default_factory=list)
    dispositions: dict[str, Disposition] = field(default_factory=dict)
    blocking_claims: dict[str, str] = field(default_factory=dict)
    harness_versions: dict[str, dict[str, object]] = field(
        default_factory=dict
    )
    completed_chunks: set[str] = field(default_factory=set)
    chunk_publishes: dict[str, dict[str, str]] = field(default_factory=dict)
    reviewed_ok: set[str] = field(default_factory=set)
    reviews: list[ReviewRecord] = field(default_factory=list)
    reader_turns: dict[str, tuple[tuple[str, str], ...]] = field(
        default_factory=dict
    )
    plan_history: dict[str, tuple[PlanVersion, ...]] = field(
        default_factory=dict
    )
    plan_approvals: dict[str, ApprovedPlan] = field(default_factory=dict)
    plan_settled: dict[str, SettledPlan] = field(default_factory=dict)
    picks: list[JudgePick] = field(default_factory=list)
    last_branch_node: str | None = None
    published: list[str] = field(default_factory=list)
    nodes: dict[str, NodeResult] = field(default_factory=dict)


def encode(state: RunState) -> dict:
    """
    The JSON-serializable form of *state*, as the state file holds it.

    :param state: The run's state.
    :returns: The payload, versioned with :data:`RUN_STATE_VERSION`.
    """
    return {
        'version': RUN_STATE_VERSION,
        'run_id': state.run_id,
        'pipeline': state.pipeline,
        'plan_of_record': state.plan_of_record,
        'subtasks': [{'id': s.id, 'title': s.title} for s in state.subtasks],
        'active_subtask': state.active_subtask,
        'active_is_first': state.active_is_first,
        'completed': sorted(state.completed),
        'sessions': list(state.sessions),
        'decisions': [
            {'module': module_id, 'text': text}
            for module_id, text in state.decisions
        ],
        'referrals': [
            {'module': module_id, 'text': text}
            for module_id, text in state.referrals
        ],
        'dispositions': {
            ident: {'verdict': d.verdict, 'reason': d.reason}
            for ident, d in state.dispositions.items()
        },
        'blocking_claims': dict(state.blocking_claims),
        'harness_versions': {
            label: {'runs': entry['runs'], 'versions': _copied(entry)}
            for label, entry in state.harness_versions.items()
        },
        'completed_chunks': sorted(state.completed_chunks),
        'chunk_publishes': {
            chunk: dict(entry)
            for chunk, entry in state.chunk_publishes.items()
        },
        # Which writers already cleared a review gate IN THIS RUN.
        # Held in memory it was lost on --resume, and the judge was
        # then told nothing — so it started a verification build it
        # could never finish inside one turn, stated no SELECT, and
        # the first candidate won by default.
        'reviewed_ok': sorted(state.reviewed_ok),
        'reviews': [r.model_dump(mode='json') for r in state.reviews],
        # The planner's conversation is buffered in memory the moment
        # its VM is freed, and that VM is then DELETED — so this buffer
        # is the only copy. Without it in the state, a --resume past
        # the plan stage publishes with no session record at all: the
        # stage is already `completed` so it never re-runs, and the
        # session it would re-read is gone.
        'reader_turns': {
            node: [list(pair) for pair in turns]
            for node, turns in state.reader_turns.items()
        },
        'plan_history': {
            node: [
                {'number': v.number, 'text': v.text, 'source': v.source}
                for v in versions
            ]
            for node, versions in state.plan_history.items()
        },
        'plan_approvals': {
            node: approved.model_dump(mode='json')
            for node, approved in state.plan_approvals.items()
        },
        'plan_settled': {
            node: settled.model_dump(mode='json')
            for node, settled in state.plan_settled.items()
        },
        'judge_picks': [p.model_dump(mode='json') for p in state.picks],
        'last_branch_node': state.last_branch_node,
        'published': list(state.published),
        'nodes': {
            node_id: {
                'kind': node.kind,
                'branch': node.branch,
                'worktree': node.worktree,
                'output': node.output,
                'verdict': node.verdict,
                'selected': node.selected,
            }
            for node_id, node in state.nodes.items()
        },
    }


def _copied(entry: dict[str, object]) -> dict[object, object]:
    """:returns: A copy of a harness entry's ``versions`` mapping."""
    versions = entry['versions']
    return dict(versions) if isinstance(versions, dict) else {}


def _non_empty(text: str) -> str:
    """:returns: *text*, when it is not empty."""
    if not text:
        raise ValueError('must not be empty')
    return text


#: A saved string that must say something.
_Named = Annotated[str, AfterValidator(_non_empty)]


def _commit(seed: str) -> str:
    """:returns: *seed*, when it is empty or a git object id."""
    if seed and not _COMMIT_RE.fullmatch(seed):
        raise ValueError('not a commit')
    return seed


def _cli(name: str) -> str:
    """:returns: *name*, when it is a harness CLI the launcher knows."""
    if name not in harness_versions.CLIS:
        raise ValueError('not a known CLI')
    return name


#: A harness CLI's name, e.g. ``claude``.
_Cli = Annotated[str, AfterValidator(_cli)]


class _ModuleNote(SavedModel):
    """A decision or referral, as saved: ``{module, text}``."""

    module: _Named
    text: _Named


class _ChunkPublish(SavedModel):
    """
    A published chunk, as saved: ``{seed, pr}``.

    A malformed field becomes ``''``, so the next chunk's PR simply goes
    without its link.
    """

    seed: Annotated[str, AfterValidator(_commit)] = ''
    pr: str = ''


class _HarnessRecord(SavedModel):
    """
    The versions one harness ran, as saved.

    Anything malformed is dropped rather than trusted: a bad entry would
    otherwise be compared against, and reported as a version change
    that never happened.
    """

    runs: _Cli
    versions: Annotated[dict[_Cli, str], KEPT]

    @model_validator(mode='after')
    def _some_version(self) -> _HarnessRecord:
        """:returns: The record, when it kept a version."""
        if not self.versions:
            raise ValueError('no version kept')
        return self


class _SavedNode(SavedModel):
    """A completed node, as saved."""

    kind: _Named = 'reader'
    branch: str | None = None
    worktree: str | None = None
    output: str = ''
    verdict: str | None = None
    selected: str | None = None


class _SavedState(SavedModel):
    """
    The state file, as :func:`encode` writes it.

    Read with :data:`FROM_STATE`, so a malformed value restores as its
    default and a malformed entry is dropped (see
    :mod:`sbx_omnigent.runner.records.saved`). Keys added after
    :data:`RUN_STATE_VERSION` was set are absent from older state; each
    restores the old, empty behaviour.
    """

    pipeline: str = ''
    plan_of_record: str | None = None
    subtasks: Annotated[tuple[Subtask, ...], KEPT] = ()
    active_subtask: str | None = None
    active_is_first: StrictBool = False
    completed: Strings = ()
    sessions: Strings = ()
    decisions: Annotated[tuple[_ModuleNote, ...], KEPT] = ()
    referrals: Annotated[tuple[_ModuleNote, ...], KEPT] = ()
    dispositions: Annotated[dict[str, Disposition], KEPT] = Field(
        default_factory=dict
    )
    blocking_claims: Annotated[dict[str, str], KEPT] = Field(
        default_factory=dict
    )
    harness_versions: Annotated[dict[str, _HarnessRecord], KEPT] = Field(
        default_factory=dict
    )
    completed_chunks: Strings = ()
    chunk_publishes: Annotated[dict[str, _ChunkPublish], KEPT] = Field(
        default_factory=dict
    )
    reviewed_ok: Strings = ()
    reviews: Annotated[tuple[ReviewRecord, ...], KEPT] = ()
    reader_turns: Annotated[dict[str, Pairs], KEPT] = Field(
        default_factory=dict
    )
    plan_history: Annotated[
        dict[str, Annotated[tuple[PlanVersion, ...], KEPT]], KEPT
    ] = Field(default_factory=dict)
    plan_approvals: Annotated[dict[str, ApprovedPlan], KEPT] = Field(
        default_factory=dict
    )
    plan_settled: Annotated[dict[str, SettledPlan], KEPT] = Field(
        default_factory=dict
    )
    judge_picks: Annotated[tuple[JudgePick, ...], KEPT] = ()
    last_branch_node: str | None = None
    published: Strings = ()
    nodes: Annotated[dict[str, _SavedNode], KEPT] = Field(default_factory=dict)


def decode(raw: dict | None, run_id: str) -> RunState:
    """
    Read a previous attempt's state back, refusing what it cannot trust.

    Malformed entries are dropped rather than trusted: a resumed run
    must not die over one bad bookkeeping entry. Only nodes recorded as
    COMPLETE are restored; an incomplete one must look like it never
    ran, so it is re-cut and re-driven rather than treated as an
    upstream that downstream stages can inherit from.

    :param raw: The state file's contents, or ``None`` when there is no
        usable file.
    :param run_id: The run being resumed, to name in a refusal.
    :returns: The restored state.
    :raises PipelineRunError: If there is no state, or it was written by
        an incompatible version — better to refuse than to resume from
        something misread.
    """
    if raw is None:
        raise PipelineRunError(
            f'cannot resume run {run_id!r}: no usable state '
            f'file. Runs started before state was recorded, or whose '
            f'run directory was removed, cannot be resumed — start a '
            f'fresh run id instead.'
        )
    version = raw.get('version')
    if version != RUN_STATE_VERSION:
        raise PipelineRunError(
            f'cannot resume run {run_id!r}: its state is '
            f'version {version!r}, this build writes '
            f'{RUN_STATE_VERSION}.'
        )
    saved = _SavedState.model_validate(raw, context=FROM_STATE)
    completed = set(saved.completed)
    return RunState(
        run_id=run_id,
        pipeline=saved.pipeline,
        plan_of_record=saved.plan_of_record,
        subtasks=list(saved.subtasks),
        active_subtask=saved.active_subtask,
        active_is_first=saved.active_is_first,
        completed=completed,
        sessions=list(saved.sessions),
        decisions=[(n.module, n.text) for n in saved.decisions],
        referrals=[(n.module, n.text) for n in saved.referrals],
        dispositions=dict(saved.dispositions),
        blocking_claims=dict(saved.blocking_claims),
        harness_versions={
            label: {'runs': record.runs, 'versions': dict(record.versions)}
            for label, record in saved.harness_versions.items()
        },
        completed_chunks=set(saved.completed_chunks),
        chunk_publishes={
            chunk: {'seed': entry.seed, 'pr': entry.pr}
            for chunk, entry in saved.chunk_publishes.items()
        },
        reviewed_ok=set(saved.reviewed_ok),
        reviews=list(saved.reviews),
        reader_turns=dict(saved.reader_turns),
        plan_history=dict(saved.plan_history),
        plan_approvals=dict(saved.plan_approvals),
        plan_settled=dict(saved.plan_settled),
        picks=list(saved.judge_picks),
        last_branch_node=saved.last_branch_node,
        published=list(saved.published),
        nodes={
            node_id: NodeResult(
                node_id,
                node.kind,
                branch=node.branch,
                worktree=node.worktree,
                output=node.output,
                verdict=node.verdict,
                selected=node.selected,
            )
            for node_id, node in saved.nodes.items()
            if node_id in completed
        },
    )
