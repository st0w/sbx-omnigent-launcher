"""The omni-sbx-pipeline command: preflight, then drive the run."""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Callable

import click

from sbx_omnigent import agy
from sbx_omnigent.pipeline.load import load_pipeline
from sbx_omnigent.pipeline.model import PipelineConfig
from sbx_omnigent.runner.agents import AgentInstaller, install_agents
from sbx_omnigent.runner.errors import PipelineRunError
from sbx_omnigent.runner.limits import _DEFAULT_TURN_TIMEOUT_S
from sbx_omnigent.runner.pipeline_source import PipelineSource
from sbx_omnigent.runner.plan_approval.digest import approval_source
from sbx_omnigent.runner.plan_approval.github_setup import (
    check_plan_approval,
    github_gate,
    refuse_github_target,
    refuse_unplanned_build,
)
from sbx_omnigent.runner.preflight.disk import preflight_disk
from sbx_omnigent.runner.preflight.egress import (
    preflight_egress,
    read_operator_egress,
)
from sbx_omnigent.runner.preflight.harnesses import (
    ensure_agy_harvester,
    preflight_codex_auth,
    preflight_codex_login,
)
from sbx_omnigent.runner.preflight.publish import resolve_publish_token
from sbx_omnigent.runner.preflight.sandbox import (
    ensure_pipeline_image,
    preflight_sbx,
)
from sbx_omnigent.runner.preflight.served_agy import require_served_agy
from sbx_omnigent.runner.preflight.served_codex import require_served_codex
from sbx_omnigent.runner.repo_pipeline import (
    RepoPipeline,
    in_repo_path,
    read_pipeline,
)
from sbx_omnigent.runner.repo_resume import read_resumed
from sbx_omnigent.runner.resume import (
    _resume_worktree_count,
    reclaim_for_resume,
    refuse_other_pipeline,
)
from sbx_omnigent.runner.run import PipelineRunner
from sbx_omnigent.runner.run_folder import runs_root
from sbx_omnigent.runner.run_root import RunHome, run_home
from sbx_omnigent.runner.server_client import (
    login_home,
    require_login_for_sharing,
    server_transport,
    session_client,
    share_target,
)
from sbx_omnigent.runner.status import RunStatus, status_path
from sbx_omnigent.runner.systemd_ready import notify_ready
from sbx_omnigent.sbx_access.access import SbxAccess, sbx_access
from sbx_omnigent.sbx_access.host_facts import HostFacts
from sbx_omnigent.swarm_session import SwarmSessionClient
from sbx_omnigent.vm_budget.disk import DiskReservations
from sbx_omnigent.vm_budget.ledger import Ledger
from sbx_omnigent.worktrees import WorktreeManager

#: The exit status of a run a review gate blocked. A completed or
#: provisioned run exits 0, and any error 1: a refused preflight, a
#: failed run, or click's own. Click exits 2 for a usage error, as
#: ``run-runner.sh`` does for a bad setting, so a blocked run, which
#: used to exit 0 like a completed one, has a status of its own.
EXIT_BLOCKED = 3

#: The exit status after Ctrl-C, by shell convention.
EXIT_INTERRUPTED = 130


@click.command('pipeline')
@click.option(
    '-c',
    '--config',
    'config_path',
    default=None,
    type=click.Path(exists=True),
    help='Path to the pipeline.yaml. Or --pipeline-in-repo.',
)
@click.option(
    '--pipeline-in-repo',
    default=None,
    callback=lambda _ctx, _param, value: (
        None if value is None else in_repo_path(value)
    ),
    help="The pipeline's path inside the --publish-repo repository: "
    'the pipeline and the code the run builds on are read from its '
    'default branch on GitHub, at one commit. In place of -c.',
)
@click.option(
    '--server',
    envvar='OMNI_SERVER',
    default='http://localhost:6767',
    show_default=True,
    help='Omnigent server URL.',
)
@click.option(
    '--login-home',
    'login_home_path',
    envvar='OMNI_LOGIN_HOME',
    default=None,
    type=click.Path(exists=True, file_okay=False, resolve_path=True),
    help='On a server with accounts, the HOME that `omnigent login` ran '
    'with for the runner: it signs in as that non-admin account, from '
    'the login stored in its .omnigent folder.',
)
@click.option(
    '--share-with',
    envvar='OMNI_SHARE_WITH',
    default=None,
    callback=share_target,
    help='Omnigent account to share every session with, so it appears '
    "in that person's web UI: planners with edit access (to answer "
    'them), the rest read-only.',
)
@click.option(
    '--canonical-root',
    envvar='OMNI_SBX_CANONICAL_ROOT',
    default=None,
    help='Folder for the repo mirrors, kept bundles and disk records. '
    'Required unless --run-root is set, which keeps them in its '
    '`canonical` folder; with --run-root it must lie inside it.',
)
@click.option(
    '--worktree-root', envvar='OMNI_SBX_WORKTREE_ROOT', required=True
)
@click.option(
    '--run-root',
    envvar='OMNI_SBX_RUN_ROOT',
    default=None,
    help="For a runner per project: the project's own folder, which "
    'holds its runs, mirrors and records instead of the worktree root. '
    "It must belong to this runner's user, and no other user may "
    'write it.',
)
@click.option(
    '--sbx-service',
    envvar='OMNI_SBX_SERVICE',
    default=None,
    help="The sbx service's socket, for a runner that does not run sbx "
    "as the server's user. Unset, the runner runs sbx itself.",
)
@click.option('--run-id', default=None, help='Unique run id (default: name).')
@click.option(
    '--publish-repo', default=None, help='Push target (default: repo).'
)
@click.option(
    '--publish-token-file',
    default=None,
    type=click.Path(exists=True, dir_okay=False),
    help='File holding ONLY the token used to push and open PRs, so a '
    'dedicated pipeline identity ships the work instead of yours. '
    'Keeps the secret out of shell history and ps.',
)
@click.option(
    '--publish-token-command',
    default=None,
    help='Command whose stdout is that token (a keychain, pass, vault, '
    'or secret-manager read). Run as argv, never through a shell.',
)
@click.option(
    '--resume',
    is_flag=True,
    help='Continue the run with this --run-id instead of starting '
    'clean: reuse its hub, skip the stages it already finished, and '
    're-cut only what is left.',
)
@click.option(
    '--turn-timeout',
    type=float,
    default=None,
    help="Seconds one agent turn may take (overrides the pipeline's "
    'turn_timeout). Raise it when stages stop to ask you questions — '
    'that wait is spent inside the turn budget.',
)
@click.option(
    '--skip-disk-check',
    is_flag=True,
    help='Skip the preflight that refuses to start when free disk '
    'cannot cover the run (a host that fills mid-run leaves guest '
    'filesystems remounted read-only).',
)
@click.option(
    '--no-auto-harvest',
    is_flag=True,
    help='Do not start an agy token harvester for this run; refuse '
    'instead when the swap secret is stale (use when a harvester '
    'already runs elsewhere). Through --sbx-service none is ever '
    "started: the service's user runs it.",
)
@click.option('--keep', is_flag=True, help='Leave VMs + worktrees.')
@click.option(
    '--no-interactive-plan',
    is_flag=True,
    help='Do not block the planning phase on human approval (automated '
    "runs); use the planner's single-turn output as-is.",
)
@click.option(
    '--plan-approval',
    type=click.Choice(['session', 'digest', 'github']),
    default='session',
    show_default=True,
    help='How the plan is approved: a human typing APPROVED in the '
    "planner session; an approval record naming the plan's digest; or, "
    'once the plan is final, a review on GitHub by --plan-approver '
    '(a run an agent starts; see docs/PIPELINES.md).',
)
@click.option(
    '--plan-approver',
    type=click.IntRange(min=1),
    default=None,
    help='With --plan-approval github: the numeric GitHub user id whose '
    'approval starts the build. The publish token must act as another '
    'account.',
)
@click.option(
    '--no-auto-approve',
    is_flag=True,
    help='Fail a turn that opens an interactive prompt instead of '
    'answering it. The default accepts a permission prompt, because '
    'the microVM is the containment boundary, and declines a question '
    'picker with a note to ask in a normal message. Use this to watch '
    'what agents actually ask for.',
)
@click.option(
    '--skip-agy-check',
    is_flag=True,
    help='Skip the preflight that refuses to start an agy pipeline on a '
    'stale swap secret (use when the harvester runs on another host).',
)
@click.option(
    '--skip-codex-check',
    is_flag=True,
    help='Skip the check that the server accepts the host Codex login '
    '(the WebSocket handshake in `codex doctor`). For a network that '
    'blocks WebSockets but reaches Codex over HTTPS. An expired access '
    'token is still refused.',
)
def main(
    config_path: str | None,
    pipeline_in_repo: str | None,
    server: str,
    login_home_path: str | None,
    share_with: str | None,
    canonical_root: str | None,
    worktree_root: str,
    run_root: str | None,
    sbx_service: str | None,
    run_id: str | None,
    publish_repo: str | None,
    publish_token_file: str | None,
    publish_token_command: str | None,
    resume: bool,
    turn_timeout: float | None,
    skip_disk_check: bool,
    no_auto_harvest: bool,
    keep: bool,
    no_interactive_plan: bool,
    plan_approval: str,
    plan_approver: int | None,
    no_auto_approve: bool,
    skip_agy_check: bool,
    skip_codex_check: bool,
) -> None:
    """Fire a pipeline.yaml; provision-only when it has no task."""
    check_plan_approval(
        plan_approval, plan_approver, interactive=not no_interactive_plan
    )
    # Where this run keeps its work; a run root another user could
    # change is refused here, before anything is written to it.
    home = run_home(
        run_root=run_root,
        canonical_root=canonical_root,
        worktree_root=worktree_root,
    )
    login = login_home(login_home_path)
    require_login_for_sharing(login, share_with)
    transport = server_transport(server, login=login)
    client = session_client(
        server,
        transport=transport,
        share_with=share_with,
        auto_approve=not no_auto_approve,
    )

    def publish_token_provider() -> str | None:
        return resolve_publish_token(
            publish_token_file, publish_token_command
        )

    # Resolve ONCE now to validate: a bad path or a failing keychain
    # read should cost two seconds, not a finished module. The VALUE is
    # deliberately discarded — publish re-reads it at push time, hours
    # later, because a token captured here can be rotated or expired by
    # then and a run that publishes at the end has no way to notice.
    publish_token_provider()
    config, from_repo = _pipeline(
        config_path,
        pipeline_in_repo,
        resume=resume,
        run_id=run_id,
        publish_repo=publish_repo,
        home=home,
        publish_token=publish_token_provider,
    )
    refuse_unplanned_build(plan_approver, config)
    # A config problem, so it refuses in seconds, before sbx is asked.
    # The sbx service gives the gate the operator's list itself.
    operator_egress = (
        None
        if sbx_service
        else read_operator_egress(config, worktree_root)
    )
    # Published beside the allowlist; every VM of the run waits for
    # room on it.
    access = sbx_access(sbx_service, worktree_root)
    vm_budget = Ledger(worktree_root, listed=access.listing, say=click.echo)
    # Before any VM, from the file as it is now: an agent the server
    # refuses costs seconds, and no edit needs a server restart.
    agent_ids = install_agents(config, AgentInstaller(server, transport))
    if from_repo is not None:
        # The last read of the pipeline's folder: its skills.
        from_repo.release()
    # The folder this pipeline's runs live in, apart from another
    # pipeline's runs of the same id. The worktree root itself keeps
    # what the server publishes there, read above and below.
    runs = runs_root(
        home.base, config.name, run_id or config.name, resume=resume
    )
    # Before any VM: a token that could approve as the approver makes
    # the approval worthless, and it is one call to tell.
    refuse_github_target(
        plan_approver,
        repo_url=publish_repo or config.repo,
        manager=lambda: _worktree_manager(
            config,
            canonical_root=home.canonical_root,
            worktree_root=runs,
            publish_token=publish_token_provider,
            access=access,
        ),
    )
    # Before anything touches sbx, including the resume reclaim below,
    # which disposes VMs through the server.
    preflight_sbx(vm_budget, access)
    on_disk = 0
    if resume:
        # BEFORE the gate, not inside runner.run() behind it: a resume
        # was refused by space the resume itself would have freed
        # seconds later.
        resumed = run_id or config.name
        manager = WorktreeManager(
            canonical_root=home.canonical_root,
            worktree_root=runs,
            default_branch=config.base_branch or 'main',
            share_tree=access.share_tree,
        )
        # Before the reclaim, which disposes the VMs the state lists:
        # in another pipeline's run, those are that run's live VMs.
        refuse_other_pipeline(
            manager.read_run_state(resumed), resumed, config.name
        )
        reclaim_for_resume(
            run_id=resumed,
            canonical_root=home.canonical_root,
            worktree_root=runs,
            server=server,
            keep=keep,
            default_branch=config.base_branch or 'main',
            manager=manager,
            config=config,
            client=client,
        )
        # Counted AFTER the reclaim, from what is left, rather than
        # counted before and adjusted by what the reclaim reports.
        on_disk = _resume_worktree_count(
            runs, resumed, manager.read_run_state(resumed)
        )
    # A host that fills mid-run corrupts the VMs it is hosting, so
    # refuse here rather than discover it as read-only filesystems.
    # Skipping the check still sets the run's disk aside, so a run
    # started beside it counts it. A refusal below ends the process,
    # which frees the reservation; the run frees it when it ends.
    disk_room = DiskReservations(worktree_root)
    preflight_disk(
        config,
        keep=keep,
        worktrees_on_disk=max(0, on_disk),
        reservations=disk_room,
        run=run_id or config.name,
        check=not skip_disk_check,
        host=access.host(),
    )
    # Before ANY VM is provisioned: a Codex pipeline on a dead token
    # would otherwise fail every turn, minutes and several microVMs in.
    _check_codex(
        config, access.host() if sbx_service else None,
        skip_login=skip_codex_check,
    )
    # An agy pipeline needs a live harvester or every agy turn dies
    # unauthenticated. Through the sbx service, the service's user
    # runs it, and it is checked here, with the other credentials.
    if sbx_service and not skip_agy_check:
        require_served_agy(config, access.host())
    # A unit an agent starts waits for this (Type=notify), so a refusal
    # above fails the agent's `systemctl start` rather than a run it
    # was told had started. What follows can take minutes.
    notify_ready()
    # Last, because it boots a VM: a host the setup or gate needs is
    # found missing here, not after every review has passed.
    preflight_egress(
        config, access, run_id=run_id or config.name, vm_budget=vm_budget
    )
    # After the egress check, whose hosts the build needs; before the
    # harvester and the run, so a failed build costs no turn.
    pipeline_image = ensure_pipeline_image(config, access, vm_budget)
    harvester: subprocess.Popen[bytes] | None = None
    if not skip_agy_check and not sbx_service:
        # Start one (and stop it at the end) rather than making the
        # human remember a second background command.
        harvester = ensure_agy_harvester(config, auto=not no_auto_harvest)
    try:
        _drive(
            config,
            resume=resume,
            turn_timeout=turn_timeout,
            client=client,
            agent_ids=agent_ids,
            canonical_root=home.canonical_root,
            worktree_root=runs,
            run_id=run_id,
            publish_repo=publish_repo,
            publish_token=publish_token_provider,
            keep=keep,
            no_interactive_plan=no_interactive_plan,
            plan_approval=plan_approval,
            plan_approver=plan_approver,
            gate_egress=operator_egress,
            vm_budget=vm_budget,
            pipeline_image=pipeline_image,
            access=access,
            pipeline_source=None if from_repo is None else from_repo.source,
        )
    except KeyboardInterrupt:
        interrupted = True
    except PipelineRunError as exc:
        # The run's own report of what went wrong, not a fault in the
        # runner: its message and exit status 1, not a traceback.
        raise click.ClickException(f'the run failed: {exc}') from exc
    else:
        interrupted = False
    finally:
        agy.stop_harvester(harvester)
        disk_room.release()
    if interrupted:
        # Teardown has run and the harvester is stopped. A worker of a
        # parallel stage can still be inside a turn's HTTP wait, and the
        # interpreter would join it before exiting, which is the wait
        # Ctrl-C is meant to skip.
        click.echo(
            '[interrupt] stopped. --resume continues from the last '
            'completed stage.',
            err=True,
        )
        _exit_now(EXIT_INTERRUPTED)


def _check_codex(
    config: PipelineConfig, served: HostFacts | None, *, skip_login: bool
) -> None:
    """
    Refuse a Codex pipeline whose agent VMs would get a dead token.

    :param config: The parsed pipeline.
    :param served: The sbx service's host, for a runner that reaches
        sbx through it: the token the VMs get is that user's. ``None``
        for a runner that runs sbx itself, whose own token it is.
    :param skip_login: ``--skip-codex-check``.
    :raises click.ClickException: If the token is unusable.
    """
    if served is not None:
        require_served_codex(config, served, skip_login=skip_login)
        return
    preflight_codex_auth(config)
    preflight_codex_login(config, skip=skip_login)


def _exit_now(code: int) -> None:
    """
    End the process without waiting for any thread.

    :param code: The exit status; 130 for Ctrl-C, by shell convention.
    """
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(code)


def _pipeline(
    config_path: str | None,
    in_repo: str | None,
    *,
    resume: bool,
    run_id: str | None,
    publish_repo: str | None,
    home: RunHome,
    publish_token: Callable[[], str | None],
) -> tuple[PipelineConfig, RepoPipeline | None]:
    """
    The pipeline, from ``-c`` or from the repository on GitHub.

    A resumed run's pipeline is read from the repository at the commit
    the run started from (see :mod:`sbx_omnigent.runner.repo_resume`).

    :param config_path: ``-c``, or ``None``.
    :param in_repo: ``--pipeline-in-repo``, or ``None``.
    :param resume: ``--resume``.
    :param run_id: ``--run-id``, which a resume from the repository
        needs: the pipeline that names a run by default is read only
        once the run is found.
    :param publish_repo: ``--publish-repo``: with *in_repo*, where the
        pipeline and the code are read from.
    :param home: Where the run's mirrors go.
    :param publish_token: Reads the publish token, which fetches the
        repository.
    :returns: The pipeline, and with *in_repo* where it was read.
    :raises click.UsageError: For neither or both of -c and *in_repo*,
        or *in_repo* without ``--publish-repo``, or resumed without
        *run_id*.
    :raises click.ClickException: When the repository or its pipeline
        cannot be read, or the pipeline is refused.
    """
    if (config_path is None) == (in_repo is None):
        raise click.UsageError(
            'pass the pipeline as -c <file>, or as --pipeline-in-repo '
            '<path in the repository>: one of them'
        )
    if in_repo is None:
        return load_pipeline(str(config_path)), None
    if publish_repo is None:
        raise click.UsageError(
            '--pipeline-in-repo reads the pipeline from --publish-repo, '
            'its repository on GitHub: pass it'
        )
    if resume and run_id is None:
        raise click.UsageError(
            '--resume with --pipeline-in-repo needs --run-id: the '
            'pipeline that names a run by default is read only once the '
            'run is found'
        )
    manager = WorktreeManager(
        canonical_root=home.canonical_root,
        worktree_root=home.base,
        publish_token=publish_token,
    )
    mirror = manager.ensure_canonical(publish_repo)
    found = (
        read_resumed(mirror, home.base, run_id, publish_repo, in_repo)
        if resume and run_id is not None
        else read_pipeline(mirror, publish_repo, in_repo)
    )
    return found.config, found


def _worktree_manager(
    config: PipelineConfig,
    *,
    canonical_root: str,
    worktree_root: str,
    publish_token: str | Callable[[], str | None] | None,
    access: SbxAccess | None,
) -> WorktreeManager:
    """
    The host-side git manager for one run.

    :param config: The parsed pipeline.
    :param canonical_root: Host dir holding the mirrors.
    :param worktree_root: Host dir holding the run's worktrees.
    :param publish_token: The publish identity's token, or a reader.
    :param access: How this runner reaches sbx, which shares back what
        its VMs write; ``None`` when this process is sbx's user.
    :returns: The manager.
    """
    return WorktreeManager(
        canonical_root=canonical_root,
        worktree_root=worktree_root,
        default_branch=config.base_branch or 'main',
        publish_token=publish_token,
        pipeline=config.name,
        share_tree=None if access is None else access.share_tree,
    )


def _drive(
    config: PipelineConfig,
    *,
    resume: bool = False,
    turn_timeout: float | None = None,
    client: SwarmSessionClient,
    agent_ids: dict[str, str],
    canonical_root: str,
    worktree_root: str,
    run_id: str | None,
    publish_repo: str | None,
    publish_token: str | Callable[[], str | None] | None,
    keep: bool,
    no_interactive_plan: bool,
    plan_approval: str = 'session',
    plan_approver: int | None = None,
    gate_egress: tuple[str, ...] | None = None,
    vm_budget: Ledger | None = None,
    pipeline_image: str | None = None,
    access: SbxAccess | None = None,
    pipeline_source: PipelineSource | None = None,
) -> None:
    """
    Build the runner, drive the run, and report its outcome.

    The run's status record is written beside its folder, in
    *worktree_root*, which is the pipeline's folder of runs.
    *pipeline_source* is where a pipeline read from the repository was
    read, whose commit the run builds on.

    :raises PipelineRunError: When the run fails.
    :raises SystemExit: With :data:`EXIT_BLOCKED` when a review gate
        blocks the run.
    """
    run = run_id or config.name
    status = RunStatus(
        status_path(worktree_root, run), run_id=run, pipeline=config.name
    )
    manager = _worktree_manager(
        config,
        canonical_root=canonical_root,
        worktree_root=worktree_root,
        publish_token=publish_token,
        access=access,
    )
    runner = PipelineRunner(
        config,
        session_client=client,
        worktree_manager=manager,
        run_id=run,
        agent_ids=agent_ids,
        publish_repo=publish_repo,
        keep=keep,
        interactive_plan=not no_interactive_plan,
        resume=resume,
        gate_egress=gate_egress,
        vm_budget=vm_budget,
        image=pipeline_image,
        access=access,
        pipeline_source=pipeline_source,
        status=status,
        approval=approval_source(
            plan_approval,
            client,
            status=status,
            runs=worktree_root,
            run_id=run,
        ),
        final_gate=github_gate(
            plan_approver,
            manager,
            run_id=run,
            repo_url=publish_repo or config.repo,
            base_branch=config.base_branch,
            client=client,
            status=status,
        ),
        # The flag, else the pipeline's own, else the default.
        turn_timeout=next(
            (t for t in (turn_timeout, config.turn_timeout) if t is not None),
            _DEFAULT_TURN_TIMEOUT_S,
        ),
    )
    result = runner.run()
    click.echo(f'status: {result.status}')
    if result.status == 'provisioned':
        click.echo(
            'provisioned (VMs kept up; drive via the UI or '
            'omni-sbx-swarm send):'
        )
        for b in result.bindings:
            click.echo(
                f"  {b['node']} [{b['mode']}] agent={b['agent']} "
                f"session={b['session']}"
            )
        return
    if result.blocked_stage:
        click.echo(f'blocked at: {result.blocked_stage}')
    if result.published:
        click.echo(f'published: {result.published}')
    if result.status == 'blocked':
        sys.exit(EXIT_BLOCKED)
