"""The typed form of a ``pipeline.yaml``, and how its stages nest."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from sbx_omnigent.verify_spec import VerifySpec

#: Characters allowed in a sanitized name segment (dir + agent name).
_NAME_SANITIZE_RE = re.compile(r'[^a-z0-9]+')


def _sanitize(segment: str) -> str:
    """Lowercase *segment* to ``[a-z0-9-]`` for a name/dir component."""
    out = _NAME_SANITIZE_RE.sub('-', segment.lower()).strip('-')
    return out or 'x'


@dataclass(frozen=True)
class Subtask:
    """
    One ordered build increment (a campaign chunk / module).

    Either proposed by the planner (flat campaign — see
    :func:`sbx_omnigent.runner.parsing.plans.parse_subtasks`) or
    given by the human in ``subtasks:`` / ``subtask_file:``.

    :param id: Sanitized, unique chunk id used to namespace the chunk's
        node branches/worktrees (e.g. ``m0`` → ``pl/<run>/m0-tests``).
    :param title: One-line goal, handed to the builders as the chunk's
        directive alongside the plan of record.
    """

    id: str
    title: str


@dataclass(frozen=True)
class DiskSpec:
    """
    Per-unit disk estimates for the startup preflight (``disk:``).

    The runner cannot know what a project builds, and the difference is
    an order of magnitude: a compiled writer leaves GIGABYTES of build
    output in its host worktree, while a Python one leaves almost
    nothing. These default to the COMPILED case so the check errs toward
    refusing, and a lighter project can lower them.

    WHAT ``per_worktree_gb`` IS CALIBRATED ON, because the number looks
    arbitrary otherwise. Measured on this project\'s own Rust pipeline:

    * single-crate workspace: 2.2, 2.5 and 3.1 GB per writer, and 8.9 GB
      for the node that also ran the coverage gate (7.0 GB
      ``target/debug`` + 2.0 GB ``target/llvm-cov-target``)
    * the SAME pipeline once that workspace reached five crates and 381
      dependencies: one writer\'s ``target/`` reached 26 GB

    So the observed range is 2.2-26 GB, and the 2.0 default this
    replaced sat below the SMALLEST writer ever measured — it
    under-counted every instance of the case it claims to model, which
    is the one thing a check that exists to refuse must not do. 4.0
    clears the single-crate cluster with margin; anything heavier is
    project-specific and belongs in a ``disk:`` block.

    Two things multiply it, and a reader tuning ``disk:`` needs both:

    * a COVERAGE gate on a compiled language builds a SECOND full tree
      (``cargo llvm-cov`` uses its own target dir), roughly doubling the
      node that runs it. ``pytest --cov`` and ``vitest --coverage`` add
      nothing, so this is not a general multiplier.
    * the dependency graph, plus incremental artifacts accumulating
      across review rounds — that is the whole 2.2 -> 26 GB span above,
      on one pipeline whose per-node work never changed.

    :param per_vm_gb: Disk one agent microVM costs the host (its image
        snapshot + writable overlay).
    :param per_worktree_gb: Disk one WRITER's host worktree costs — its
        clone plus whatever the agent builds inside it. Reader, judge,
        and reviewer worktrees are checkouts with no build output and
        are not counted (see
        :func:`sbx_omnigent.runner.preflight.disk.writer_worktrees`).
    :param headroom_gb: Space left for the host itself.
    """

    per_vm_gb: float = 3.5
    per_worktree_gb: float = 4.0
    headroom_gb: float = 5.0


@dataclass(frozen=True)
class PipelineAgent:
    """
    One declared agent (a pipeline participant).

    :param name: Author-facing key from the ``agents:`` map.
    :param template: Shipped role template supplying the prompt, or
        ``None`` when an inline ``prompt`` is given instead.
    :param prompt: Resolved prompt text (from ``prompt``/``prompt_file``
        override, else the template). Always populated after parse.
    :param harness: Omnigent harness id (e.g. ``'claude-native'``,
        ``'antigravity-native'``, ``'codex-native'``).
    :param model: Optional model to pin at session create (not baked
        into the bundle). ``None`` = harness default.
    :param effort: Optional reasoning effort to pin at create. ``None``
        = default. Refused on an agy agent, whose effort is the tier in
        its model id (see :func:`_validate_agy_efforts`).
    :param skills_dir: Absolute path to a skills directory to copy into
        the materialized bundle, or ``None``.
    """

    name: str
    template: str | None
    prompt: str
    harness: str
    model: str | None
    effort: str | None
    skills_dir: Path | None


@dataclass(frozen=True)
class PipelineStage:
    """
    One node in the pipeline DAG.

    Either a single node (``run`` set) or a fan-out of concurrent
    isolated sub-nodes (``parallel`` set) — never both.

    :param id: Unique stage id (also the branch/dir label).
    :param run: Agent name(s) acting in this stage. One name = a solo
        node; several = a review group sharing a gate.
    :param write: When true, the stage's (single) agent is a WRITER —
        it gets its own isolated rw worktree + branch. Readers mount a
        branch ``:ro``.
    :param needs: Upstream stage ids this stage depends on (DAG edges).
        Empty = depends on the previous listed stage (linear default).
    :param from_branch: Explicit upstream stage id whose branch seeds a
        writer's worktree; ``None`` = inferred from *needs*/previous.
    :param gate: Gate kind for a multi-agent stage, e.g. consensus.
    :param on_block: Stage id to loop back to when the gate blocks.
    :param selects: When set (e.g. ``'branch'``), the stage's agent is a
        JUDGE that picks a winning upstream branch.
    :param verifies: When set (``'findings'``), the stage's agent is a
        VERIFIER: it reads the non-blocking findings this module's
        reviewers raised and checks each against the code, so a finding
        that does not reproduce, or that the codebase already records,
        never becomes an issue somebody has to triage by hand.
    :param checks: When set, the stage's agent is a CHECKER. Naming a
        tests stage, it reads the frozen suite beside the brief and the
        plan before any writer builds against them, and stops the run
        when they cannot all be satisfied (#50). Naming a planner stage,
        it checks the plan's claims about existing code inside that
        stage's approval loop, before the plan is final (#49).
    :param scans: When set, the stage's agent runs the claude-security
        plugin over the named writer's branch, once per module, and
        blocks on a Critical or High finding.
    :param scan_effort: The scan's tier: ``low``, ``medium`` (the
        default for a scan) or ``high``; ``None`` for any other stage.
    :param parallel: Concurrent sub-stages (each a full PipelineStage),
        for competing isolated writers.
    """

    id: str
    run: tuple[str, ...] = ()
    write: bool = False
    needs: tuple[str, ...] = ()
    from_branch: str | None = None
    gate: str | None = None
    on_block: str | None = None
    selects: str | None = None
    verifies: str | None = None
    checks: str | None = None
    scans: str | None = None
    scan_effort: str | None = None
    #: Hold this writer to TEST code only — every path it changes must
    #: match ``test_paths`` (or ``generated``). Declared per stage
    #: rather than inferred from the template: a pipeline may run the
    #: tdd-writer template somewhere that legitimately is not gated.
    tests_only: bool = False
    parallel: tuple[PipelineStage, ...] = ()


@dataclass(frozen=True)
class PublishSpec:
    """
    How to publish the pipeline's result.

    :param mode: ``'pr'`` (draft PR) or ``'local'`` (push branch only)
        or ``'none'`` (leave the branch, publish nothing).
    :param branch: Stage id whose branch is published; ``None`` = the
        last writer/selected branch (resolved by the runner).

    Every pull request targets the pipeline's ``base_branch``. Chunks
    used to be stacked on each other, and merging one PR with its
    branch deleted closed the next; see :func:`_parse_publish`.
    """

    mode: str = 'none'
    branch: str | None = None


@dataclass(frozen=True)
class PipelineConfig:
    """
    A fully-parsed ``pipeline.yaml``.

    :param name: Pipeline name (namespace for agents); defaults to the
        file stem.
    :param repo: Repo URL or local path to cut worktrees from.
    :param base_branch: Branch to cut from; ``None`` = repo default.
    :param agents: ``{name: PipelineAgent}`` in declaration order.
    :param stages: The DAG, in declaration order.
    :param publish: Publish spec.
    :param task: Optional task text; when present the runner runs to
        completion, else it provisions and hands off.
    :param acceptance: Optional acceptance-contract text.
    :param plan_artifact: Optional repo-relative path the approved plan
        of record is committed to on the published branch; ``None`` uses
        the default ``docs/plans/<name>.md``.
    :param context: Optional pipeline-wide project context baked into
        EVERY agent's system prompt at materialize (a project-wide
        guidance layer shared by all roles); ``None`` = no shared
        context. See :func:`_prompt_with_context`.
    :param subtasks: Human-supplied ordered modules (per-module campaign
        mode) from ``subtasks:`` / ``subtask_file:``; empty = none, so
        the runner uses a single pass or the planner-proposed (flat)
        campaign instead.
    :param disk: Per-unit estimates for the startup disk preflight.
        Defaults suit a compiled language; see :class:`DiskSpec`.
    :param verify: The mechanical gate run before publish — the
        project's own test/coverage command, executed in a disposable
        sandbox on the branch about to ship. ``None`` = no gate, and
        nothing in the pipeline ever executes the tests.
    :param turn_timeout: Seconds one agent turn may take before the
        runner gives up; ``None`` uses the runner default. Raise it for
        a pipeline whose stages stop to ask the human questions — that
        wait is spent inside the turn's budget.
    :param setup: How an agent prepares its microVM before working —
        toolchain installs and the like. Relayed into every builder and
        reviewer turn, because a VM that lacks a compiler is exactly
        where agents stop verifying and start guessing.
    :param generated: Glob patterns for files that do NOT count as
        implementation (lockfiles and other build output). Empty uses
        the runner's default set. See
        :meth:`sbx_omnigent.runner.writer_policy.WriterPolicy._require_implementation`.
    :param test_paths: Glob patterns a ``tests_only`` stage may change.
        Unset uses the built-in default. Dependency manifests are NOT
        listed here: a test needing a new dev-dependency must edit
        ``Cargo.toml``, and every greenfield module in this project's
        history did exactly that — they are allowed via ``generated``
        and the ordinary guarded-file review instead.
    :param guarded: Glob patterns for files that ARE a check — the
        configuration of a gate, linter, auditor or CI workflow, and the
        suppression/ignore lists they read. A writer editing one of
        these can turn a red gate green without fixing anything, so any
        change to them is named to the reviewers instead of passing
        silently. There is NO default set on purpose: which files
        constitute a check is a property of the project, not of this
        launcher, and hard-coding names like ``deny.toml`` would teach
        it one ecosystem's tooling. Empty disables the surfacing.
    """

    name: str
    repo: str
    base_branch: str | None
    agents: dict[str, PipelineAgent]
    stages: tuple[PipelineStage, ...]
    publish: PublishSpec
    task: str | None = None
    acceptance: str | None = None
    plan_artifact: str | None = None
    context: str | None = None
    setup: str | None = None
    generated: tuple[str, ...] = ()
    guarded: tuple[str, ...] = ()
    #: What a ``tests_only`` stage may change. Empty means the built-in
    #: default set (``runner.writer_policy._TEST_PATH_GLOBS``).
    test_paths: tuple[str, ...] = ()
    #: Boot writer VMs while the interactive planner waits on a human.
    prewarm: bool = True
    #: Hosts the pipeline's setup and gate fetch, checked against the
    #: operator's allowlist before any turn. Empty checks nothing.
    egress: tuple[str, ...] = ()
    subtasks: tuple[Subtask, ...] = ()
    turn_timeout: float | None = None
    verify: VerifySpec | None = None
    image: ImageSpec | None = None
    disk: DiskSpec = field(default_factory=DiskSpec)
    source_path: Path | None = field(default=None, compare=False)


def _iter_stages(
    stages: tuple[PipelineStage, ...],
) -> list[PipelineStage]:
    """Flatten stages + their parallel sub-stages into one list."""
    out: list[PipelineStage] = []
    for stage in stages:
        out.append(stage)
        out.extend(stage.parallel)
    return out


@dataclass(frozen=True)
class ImageSpec:
    """
    The pipeline's toolchain image (``image:``, #38).

    Built once per recipe into a local sbx template, which every agent
    sandbox and the verify gate then boot from, instead of each one
    installing the same toolchain at run time.

    :param base: The image the build starts from (``image.from``); it
        must carry Omnigent's host, so it is the host image the server
        runs, e.g. ``ghcr.io/omnigent-ai/omnigent-host:v0.20.0``.
    :param setup: Shell run once, as root, in the build sandbox.
    :param cpus: CPUs for the build sandbox; ``None`` for sbx's default.
    :param memory: Memory for the build sandbox, e.g. ``"8g"``.
    :param timeout_s: How long the setup may run.
    """

    base: str
    setup: str
    cpus: int | None = None
    memory: str | None = None
    timeout_s: float = 3600.0
    claude_plugins: tuple[str, ...] = ()
