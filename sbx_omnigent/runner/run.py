"""Deterministic DAG runner for declarative pipelines.

Drives a parsed ``pipeline.yaml`` to completion on the
branch-as-artifact model (see ``docs/PIPELINES.md``): each
WRITER node works in its own isolated worktree + branch (never a
shared filesystem), reviewers and judges read a branch ``:ro``, and
the trusted host plane does all git.

The runner is the deterministic control plane: it walks the stages,
provisions each node's mount, drives one turn at a time, parses the
``VERDICT:`` / ``SELECT:`` lines, loops a review gate back to its
writer, and publishes the final branch. It replaces the prose
coordinator for a *defined* pipeline; the coordinator stays for
interactive work.

A pipeline with a ``task:`` runs to completion. Without one, the runner
PROVISIONS the topology (each node's isolated worktree + microVM
session) and hands back the role→session bindings for a human (or the
coordinator) to drive — the VMs are left up.

Node kinds (derived from a stage):
- **reader** — a read-only producer (e.g. a planner): mounts a tree
  ``:ro`` and emits text (a design) used as downstream context.
- **writer** (``write: true``) — an isolated ``rw`` worktree cut from an
  upstream branch (inheritance) or the base; committed to its branch.
- **review** (``gate:``/``on_block:``) — one or more reviewers mount the
  target writer's branch ``:ro`` and vote; a block loops back to the
  writer with the findings, up to a round cap.
- **judge** (``selects:``) — mounts a compare tree of competing branches
  and picks a winner.
"""

from __future__ import annotations

import threading
from collections.abc import Callable

from sbx_omnigent import run_image
from sbx_omnigent.pipeline.image_spec import image_tag
from sbx_omnigent.pipeline.model import (
    PipelineConfig,
    PipelineStage,
    _iter_stages,
)
from sbx_omnigent.runner.briefing import Briefing
from sbx_omnigent.runner.campaign import Campaign, CampaignHooks
from sbx_omnigent.runner.captures import TurnCapture
from sbx_omnigent.runner.checkpoint import RunCheckpoint
from sbx_omnigent.runner.context import RunContext
from sbx_omnigent.runner.disk_samples import DiskSamples
from sbx_omnigent.runner.disputes import Disputes
from sbx_omnigent.runner.errors import (
    PipelineRunError,
    _Blocked,
)
from sbx_omnigent.runner.failure_notes import (
    FailureNotes,
)
from sbx_omnigent.runner.filing import FindingFiler
from sbx_omnigent.runner.forfeits import Forfeits
from sbx_omnigent.runner.gate import VerifyGate
from sbx_omnigent.runner.harness_record import HarnessRecord
from sbx_omnigent.runner.idle_writers import IdleWriters
from sbx_omnigent.runner.ledger import DecisionLedger
from sbx_omnigent.runner.limits import (
    _DEFAULT_MAX_ROUNDS,
    _DEFAULT_TURN_TIMEOUT_S,
)
from sbx_omnigent.runner.parallel import ParallelNodes
from sbx_omnigent.runner.pipeline_source import PipelineSource
from sbx_omnigent.runner.plan_approval.approval import PlanApproval
from sbx_omnigent.runner.plan_approval.source import (
    ApprovalSource,
    FinalGate,
    RecordedApproval,
    SessionApproval,
)
from sbx_omnigent.runner.progress import RunProgress
from sbx_omnigent.runner.provision import Provisioner
from sbx_omnigent.runner.publish import Publisher
from sbx_omnigent.runner.publish_target import PublishTarget
from sbx_omnigent.runner.reader_turns import ReaderTurns
from sbx_omnigent.runner.records.results import (
    NodeResult,
    RunResult,
)
from sbx_omnigent.runner.repo_records import RepoRecords
from sbx_omnigent.runner.review_book import ReviewBook
from sbx_omnigent.runner.review_turns import ReviewTurns
from sbx_omnigent.runner.review_verdicts import ReviewVerdicts
from sbx_omnigent.runner.security_records import SecurityRecords
from sbx_omnigent.runner.session_disposal import SessionDisposal
from sbx_omnigent.runner.session_driver import SessionDriver
from sbx_omnigent.runner.session_registry import SessionRegistry
from sbx_omnigent.runner.session_release import SessionRelease
from sbx_omnigent.runner.stage_dispatch import StageDispatch
from sbx_omnigent.runner.stage_kinds import (
    checks_a_planner,
    is_planner,
)
from sbx_omnigent.runner.stages.check import CheckStage
from sbx_omnigent.runner.stages.judge import JudgeStage
from sbx_omnigent.runner.stages.reader import ReaderStage
from sbx_omnigent.runner.stages.review import ReviewStage
from sbx_omnigent.runner.stages.scan import ScanStage
from sbx_omnigent.runner.stages.verify import VerifyStage
from sbx_omnigent.runner.stages.writer import WriterStage
from sbx_omnigent.runner.status import RunStatus
from sbx_omnigent.runner.triage import FindingTriage
from sbx_omnigent.runner.writer_policy import WriterPolicy
from sbx_omnigent.runner.writer_turns import WriterTurns
from sbx_omnigent.sbx_access.access import SbxAccess
from sbx_omnigent.sbx_access.host_facts import LocalHost
from sbx_omnigent.sbx_access.vm_reads import LocalReads
from sbx_omnigent.swarm_session import (
    SwarmSessionClient,
)
from sbx_omnigent.vm_budget.ledger import Ledger
from sbx_omnigent.worktrees import (
    WorktreeManager,
)


class PipelineRunner:
    """
    Execute a parsed pipeline on the branch-as-artifact model.

    :param config: The parsed pipeline.
    :param session_client: Managed-session driver.
    :param worktree_manager: Branch-model worktree manager (its
        ``worktree_root`` MUST be inside the server's worktree_root).
    :param run_id: Unique run id (dir + branch component).
    :param agent_ids: ``{agent_name: agent_id}`` (see
        :func:`~sbx_omnigent.runner.agents.install_agents`).
    :param publish_repo: Push target for publish; defaults to the
        pipeline's ``repo``.
    :param max_review_rounds: Review loop-back cap before blocking.
    :param turn_timeout: Per-turn timeout (seconds).
    :param keep: Leave sessions + worktrees for inspection at the end.
    :param interactive_plan: Block the PLANNING phase (only) on human
        approval: the planner asks questions, a human answers and posts
        APPROVED, and nothing downstream starts until then. Off for
        automated runs (and unit tests).
    :param resume: Continue a previous run of this id: reuse its hub,
        skip the stages it already finished, and re-cut only what is
        left. See
        :meth:`~sbx_omnigent.runner.checkpoint.RunCheckpoint.restore`.
    :param swap_age_s: Returns the agy swap secret's age in seconds (or
        ``None`` when unknown), checked before every agy turn. Defaults
        to the harvest's age as *access* reads it; injected in tests.
    :param status: The run's status record. Defaults to one kept in
        memory only, which a runner built outside the command uses.
    :param vm_budget: The host's VM budget, or ``None`` for none.
    :param approval: Where plan approvals come from; ``None`` for a
        phrase typed in the planner session.
    :param final_gate: Holds a plan settled in its session until it is
        approved on GitHub; ``None`` when the session has the last word.
    :param access: How the runner reaches sbx, which makes the verify
        gate's VM: itself, or the sbx service. ``None`` makes it here.
    :param pipeline_source: Where a pipeline read from its repository
        was read: a new run builds on that commit and records it, for
        a resume. ``None`` for its base branch as the run's clone finds
        it.
    """

    def __init__(
        self,
        config: PipelineConfig,
        *,
        session_client: SwarmSessionClient,
        worktree_manager: WorktreeManager,
        run_id: str,
        agent_ids: dict[str, str],
        publish_repo: str | None = None,
        max_review_rounds: int = _DEFAULT_MAX_ROUNDS,
        turn_timeout: float = _DEFAULT_TURN_TIMEOUT_S,
        keep: bool = False,
        interactive_plan: bool = True,
        resume: bool = False,
        swap_age_s: Callable[[], float | None] | None = None,
        gate_egress: tuple[str, ...] | None = None,
        image: str | None = None,
        status: RunStatus | None = None,
        vm_budget: Ledger | None = None,
        approval: ApprovalSource | None = None,
        final_gate: FinalGate | None = None,
        access: SbxAccess | None = None,
        pipeline_source: PipelineSource | None = None,
    ) -> None:
        self._config = config
        self._status = status or RunStatus(
            None, run_id=run_id, pipeline=config.name
        )
        self._progress = RunProgress()
        self._registry = SessionRegistry()
        self._sc = session_client
        self._wt = worktree_manager
        self._run_id = run_id
        self._publish_repo = publish_repo or config.repo
        self._max_rounds = max_review_rounds
        self._keep = keep
        #: Continue a previous attempt rather than starting clean.
        self._resume = resume
        self._pipeline_source = pipeline_source
        #: Stage ids whose stage FULLY completed. The authority on what
        #: a resume may skip — deliberately not "has a branch", since a
        #: pre-warmed writer has a branch before it has ever run.
        self._completed: set[str] = set()
        #: The operator's allowlist for the verify gate, as the server
        #: published it (see :func:`read_operator_egress`). ``None``
        #: only when built outside ``main()``, which keeps the default.
        self._gate_egress = gate_egress
        #: The image the run's VMs boot, as its builder named it (see
        #: :func:`ensure_pipeline_image`): this runner, or the sbx
        #: service, whose plugins it carries. Built outside ``main()``,
        #: the runner names it from the file itself.
        self._image = image if image is not None else image_tag(config)
        #: The host sbx runs on, as this runner reads it: its disk for
        #: the metrics, and agy's harvest before each agy turn.
        self._host = access.host() if access is not None else LocalHost()
        self._nodes: dict[str, NodeResult] = {}
        #: Set on Ctrl-C. Only the main thread sees the interrupt; the
        #: workers of a parallel stage read this before booting a VM or
        #: driving a turn, and stop instead.
        self._interrupted = threading.Event()
        #: Guards run bookkeeping while nodes of one stage run at the
        #: same time (see :class:`ParallelNodes`). Most individual
        #: mutations are atomic under CPython; the state SNAPSHOT is not
        #: — it walks the session list and the node map, so an append
        #: from another node mid-walk raises "changed size during
        #: iteration". Re-entrant because the guarded paths nest:
        #: creating a session saves state, and so does stage completion.
        self._lock = threading.RLock()
        self._stage_by_id: dict[str, PipelineStage] = {}
        for stage in _iter_stages(config.stages):
            if stage.run or stage.parallel:
                self._stage_by_id[stage.id] = stage
        self._ctx = RunContext(
            config=config,
            worktrees=worktree_manager,
            sessions=session_client,
            run_id=run_id,
            nodes=self._nodes,
            stage_by_id=self._stage_by_id,
            lock=self._lock,
            max_rounds=max_review_rounds,
            vm_budget=vm_budget,
            free_idle_vms=lambda: self._idle.free(),
            image=self._image,
            vm_reads=(
                access.vm_reads() if access is not None else LocalReads()
            ),
        )
        self._disk = DiskSamples(
            self._ctx, host=self._host, progress=self._progress
        )
        self._book = ReviewBook(
            self._ctx, progress=self._progress, save_state=self._save_state
        )
        self._harness = HarnessRecord(
            self._ctx, registry=self._registry, save_state=self._save_state
        )
        self._capture = TurnCapture(
            self._ctx, registry=self._registry, harness=self._harness
        )
        self._parallel = ParallelNodes(
            interrupted=self._interrupted, capture=self._capture
        )
        self._notes = FailureNotes(
            self._ctx, registry=self._registry, keep=keep
        )
        self._briefing = Briefing(self._ctx, progress=self._progress)
        self._turns = WriterTurns(
            self._ctx, progress=self._progress, briefing=self._briefing
        )
        self._disputes = Disputes(self._ctx, capture=self._capture)
        self._driver = SessionDriver(
            self._ctx,
            registry=self._registry,
            harness=self._harness,
            capture=self._capture,
            notes=self._notes,
            agent_ids=agent_ids,
            turn_timeout=turn_timeout,
            swap_age_s=swap_age_s or self._host.harvest_age_s,
            interrupted=self._interrupted,
            save_state=self._save_state,
        )
        self._disposal = SessionDisposal(
            self._ctx,
            registry=self._registry,
            keep=keep,
            save_state=self._save_state,
        )
        self._idle = IdleWriters(
            self._ctx,
            registry=self._registry,
            disposal=self._disposal,
            reconcile=lambda node_id: self._writer.reconcile_late_writes(
                node_id
            ),
        )
        self._forfeits = Forfeits(self._ctx)
        self._provisioner = Provisioner(
            self._ctx, driver=self._driver, forfeits=self._forfeits,
            disposal=self._disposal, resume=resume,
        )
        self._judge = JudgeStage(
            self._ctx,
            progress=self._progress,
            book=self._book,
            driver=self._driver,
            capture=self._capture,
            briefing=self._briefing,
            forfeits=self._forfeits,
            resume=resume,
        )
        self._ledger = DecisionLedger(self._ctx)
        self._policy = WriterPolicy(
            self._ctx, redrive_writer=self._redrive_writer
        )
        self._writer = WriterStage(
            self._ctx,
            progress=self._progress,
            book=self._book,
            driver=self._driver,
            disposal=self._disposal,
            capture=self._capture,
            disputes=self._disputes,
            policy=self._policy,
            turns=self._turns,
            idle=self._idle,
            resume=resume,
        )
        self._release = SessionRelease(
            self._ctx,
            progress=self._progress,
            registry=self._registry,
            disposal=self._disposal,
            writer=self._writer,
            idle=self._idle,
            keep=keep,
        )
        self._checks = CheckStage(
            self._ctx,
            book=self._book,
            driver=self._driver,
            capture=self._capture,
            briefing=self._briefing,
            disputes=self._disputes,
            resume=resume,
            release_session=self._release.after_stage,
        )
        self._plan = PlanApproval(
            self._ctx,
            progress=self._progress,
            driver=self._driver,
            capture=self._capture,
            checks=self._checks,
            source=RecordedApproval(
                approval or SessionApproval(session_client),
                status=self._status,
            ),
            parallel=self._parallel,
            complete=self._completed.update,
            save_state=self._save_state,
            reviews=lambda: self._book.reviews,
            final_gate=final_gate,
        )
        self._reader_turns = ReaderTurns(
            self._ctx,
            progress=self._progress,
            briefing=self._briefing,
            ledger=self._ledger,
            interactive=interactive_plan,
        )
        self._reader = ReaderStage(
            self._ctx,
            progress=self._progress,
            driver=self._driver,
            disputes=self._disputes,
            ledger=self._ledger,
            writer=self._writer,
            plan=self._plan,
            turns=self._reader_turns,
            interactive=interactive_plan,
            resume=resume,
        )
        self._verdicts = ReviewVerdicts(self._ctx, driver=self._driver)
        self._review_turns = ReviewTurns(
            self._ctx,
            progress=self._progress,
            briefing=self._briefing,
            ledger=self._ledger,
            policy=self._policy,
        )
        self._triage = FindingTriage(chunk_reviews=self._book.module_reviews)
        self._verify = VerifyStage(
            self._ctx, triage=self._triage, driver=self._driver,
            briefing=self._briefing,
        )
        self._filing = FindingFiler(
            self._ctx,
            publish_repo=self._publish_repo,
            triage=self._triage,
            chunk_reviews=self._book.module_reviews,
        )
        self._records = RepoRecords(
            self._ctx,
            chunk_reviews=self._book.module_reviews,
            chunk_picks=self._book.module_picks,
            reader_turns=lambda: self._release.reader_turns,
            plan_history=lambda: self._plan.history,
            plan_approvals=lambda: self._plan.approvals,
        )
        self._security = SecurityRecords(
            self._ctx,
            publish_repo=self._publish_repo,
            triage=self._triage,
            filing=self._filing,
            chunk_reviews=self._book.module_reviews,
        )
        self._publisher = Publisher(
            self._ctx,
            publish_repo=self._publish_repo,
            records=self._records,
            ledger=self._ledger,
            security=self._security,
            filing=self._filing,
            chunk_reviews=self._book.module_reviews,
            chunk_picks=self._book.module_picks,
            save_state=self._save_state,
        )
        self._checkpoint = RunCheckpoint(
            self._ctx,
            completed=self._completed,
            progress=self._progress,
            registry=self._registry,
            ledger=self._ledger,
            triage=self._triage,
            harness=self._harness,
            book=self._book,
            release=self._release,
            plan=self._plan,
            publisher=self._publisher,
            disposal=self._disposal,
            final_gate=final_gate,
        )
        self._publisher.preflight()
        self._review = ReviewStage(
            self._ctx,
            book=self._book,
            driver=self._driver,
            disposal=self._disposal,
            verdicts=self._verdicts,
            turns=self._review_turns,
            disputes=self._disputes,
            writer=self._writer,
            parallel=self._parallel,
        )
        self._scan = ScanStage(
            self._ctx,
            progress=self._progress,
            book=self._book,
            driver=self._driver,
            disposal=self._disposal,
            capture=self._capture,
            redrive_writer=self._redrive_writer,
            run_review=self._review.run,
        )
        self._stages = StageDispatch(
            self._ctx,
            completed=self._completed,
            runs={
                'writer': self._writer.run,
                'judge': self._judge.run,
                'verify': self._verify.run,
                'check': self._checks.run,
                'scan': self._scan.run,
                'review': self._review.run,
                'reader': self._reader.run,
            },
            status=self._status,
            progress=self._progress,
            briefing=self._briefing,
            forfeits=self._forfeits,
            parallel=self._parallel,
            book=self._book,
            release=self._release,
            sample_disk=self._disk.sample,
            save_state=self._save_state,
        )
        self._gate = VerifyGate(
            self._ctx,
            egress=gate_egress,
            redrive_writer=self._redrive_writer,
            rerun_stage=self._stages.rerun_stage,
            access=access,
        )
        self._target = PublishTarget(
            self._ctx,
            progress=self._progress,
            gate=self._gate,
            publisher=self._publisher,
        )
        self._campaign = Campaign(
            self._ctx,
            progress=self._progress,
            publisher=self._publisher,
            filing=self._filing,
            keep=keep,
            hooks=CampaignHooks(
                run_stage=self._stages.exec_top_level,
                gate=self._target.verify_winner,
                save_state=self._save_state,
                dispose_prewarmed=self._release.dispose_prewarmed,
                session_count=lambda: len(self._registry.sessions),
                dispose_sessions_since=(
                    lambda mark: self._disposal.dispose(
                        self._registry.sessions[mark:]
                    )
                ),
                sample_disk=self._disk.sample,
            ),
        )


    # ── public entry ──────────────────────────────────────────────

    def run(self) -> RunResult:
        """
        Run the pipeline: to completion with a task, else provision.

        With a ``task:`` the runner drives every stage to consensus and
        publishes. Without one it provisions each node (its worktree +
        microVM session) and returns the role→session bindings, leaving
        the VMs up for a human/coordinator to drive.

        The run's status record is kept as it goes, and ends with the
        outcome, an interruption or the error.

        :returns: The :class:`RunResult` (``status`` is ``'completed'``,
            ``'blocked'``, or ``'provisioned'``).
        :raises PipelineRunError: On a setup/turn/git failure.
        """
        if self._resume:
            # A resume refused here leaves the last attempt's record.
            self._wt.create_run(self._run_id, self._config.repo, reuse=True)
            self._checkpoint.restore()
        # A new run is claimed before its clone, so a clone that fails
        # does not leave an earlier run's outcome standing. The command
        # has already refused a new run whose folder exists.
        self._status.start(resumed=self._resume)
        try:
            if not self._resume:
                hub = self._wt.create_run(
                    self._run_id, self._config.repo, reuse=False
                )
                if self._pipeline_source is not None:
                    self._pipeline_source.start(hub, self._wt, self._run_id)
            # Before any session: each VM boots the image recorded here.
            if not self._wt.write_run_artifact(
                self._run_id,
                run_image.RECORD,
                run_image.render(self._image),
            ):
                raise PipelineRunError(
                    "could not record the run's image in its folder, so "
                    'its agent VMs could not boot it'
                )
            result = (
                self._drive_to_completion()
                if self._config.task
                else self._provisioner.run()
            )
        except KeyboardInterrupt:
            self._status.finish('interrupted')
            raise
        except Exception as exc:
            self._status.failed(exc)
            raise
        self._status.finish(
            result.status,
            blocked_stage=result.blocked_stage,
            published=self._publisher.published,
        )
        return result

    # ── run-to-completion ─────────────────────────────────────────

    def _drive_to_completion(self) -> RunResult:
        blocked: str | None = None
        finished = False
        stages = self._config.stages
        # A plan's checks go with the plan, never into a module's copy
        # of the build: one there re-checked the approved plan
        # unattended and stopped a campaign (k8s-paging-1).
        planner = [
            s for s in stages
            if is_planner(s, self._config)
            or checks_a_planner(s, self._config)
        ]
        build = [s for s in stages if s not in planner]
        try:
            try:
                if self._config.subtasks:
                    # Per-module mode: the human supplied the module
                    # list, so the WHOLE pipeline (its own planner +
                    # build) loops once per module — each module planned
                    # in-loop against the frozen prior modules.
                    self._progress.subtasks = list(self._config.subtasks)
                    self._campaign.run(
                        list(self._config.stages), per_module=True
                    )
                else:
                    # The planner runs ONCE (+ proposes the chunk list).
                    for stage in planner:
                        self._stages.exec_top_level(stage)
                    if self._campaign.applies(build):
                        self._campaign.run(build, per_module=False)
                    else:
                        for stage in build:
                            self._stages.exec_top_level(stage)
                        self._target.verify_publish_target(build)
                        self._target.publish()
                finished = True
            except _Blocked as exc:
                blocked = exc.stage_id
        finally:
            # Anything short of a clean finish — a raise, or a blocked
            # gate — keeps the run directory, because that is the only
            # copy of what --resume needs.
            self._disposal.teardown(preserve_run=not finished)
        return RunResult(
            run_id=self._run_id,
            status='blocked' if blocked else 'completed',
            published='; '.join(self._publisher.published) or None,
            final_node=self._progress.last_branch_node,
            blocked_stage=blocked,
            nodes=dict(self._nodes),
        )

    def _save_state(self) -> None:
        """
        Persist the run snapshot; see
        :meth:`~sbx_omnigent.runner.checkpoint.RunCheckpoint.save`.

        A method of the runner, not the checkpoint's, because the parts
        that save state are built before the checkpoint that holds them.
        """
        self._checkpoint.save()

    # ── node executors ────────────────────────────────────────────

    def _redrive_writer(
        self,
        stage_id: str,
        findings: str,
        *,
        message: str | None = None,
        instruction: str | None = None,
    ) -> None:
        """
        Re-drive a writer; see :meth:`WriterStage.redrive`.

        The review, scan, gate and writer-rule collaborators are given
        this, not the stage's method, because the writer stage itself
        needs the writer rules: the stage is built after them.
        """
        self._writer.redrive(
            stage_id, findings, message=message, instruction=instruction
        )
