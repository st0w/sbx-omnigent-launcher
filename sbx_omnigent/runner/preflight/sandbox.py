"""The sbx CLI and the pipeline image, ready before a run."""

from __future__ import annotations

import contextlib
from typing import IO

import click

from sbx_omnigent import image
from sbx_omnigent.pipeline.image_spec import ImageSpec, image_tag
from sbx_omnigent.pipeline.model import PipelineConfig
from sbx_omnigent.runner import vm_room
from sbx_omnigent.sbx_access.access import SbxAccess
from sbx_omnigent.vm_budget.ledger import Ledger
from sbx_omnigent.vm_budget.record import BudgetError


def ensure_pipeline_image(
    config: PipelineConfig,
    worktree_root: str,
    egress_allow: tuple[str, ...],
    vm_budget: Ledger | None = None,
) -> None:
    """
    Make sure the pipeline's image exists before any turn (#38).

    Built once per recipe: the template's name is a fingerprint of the
    recipe, so an unchanged one is reused and a changed one is a new
    build. The run's agent VMs boot it because the runner records it in
    the run's folder (:mod:`sbx_omnigent.run_image`), so a run of
    another pipeline on the same server boots its own.

    :param config: The parsed pipeline; no ``image:`` does nothing.
    :param worktree_root: The runner's ``--worktree-root``, where the
        build lock lives.
    :param egress_allow: Hosts the build may reach: the gate's list.
    :param vm_budget: The host's VM budget, which the build sandbox
        waits for room on; ``None`` for none.
    :raises click.ClickException: If the image cannot be checked for or
        built.
    """
    tag = image_tag(config)
    if tag is None or config.image is None:
        return
    held = image.try_build_lock(worktree_root)
    if held is None:
        # Another runner is building it: wait for that build rather
        # than starting a second one.
        click.echo(f'[image] {tag} is being built elsewhere; waiting for it.')
        held = image.acquire_build_lock(worktree_root)
    try:
        if image.image_built(tag):
            image.release_build_lock(held)
            click.echo(f'[image] using {tag}')
            return
        click.echo(
            f'[image] building {tag} from {config.image.base}: runs '
            f'image.setup once per recipe (often 10-20 minutes); later '
            f'runs reuse it.'
        )
        _build(
            config.image, tag, held,
            worktree_root=worktree_root,
            egress_allow=egress_allow,
            vm_budget=vm_budget,
            name=image.build_box_name(config.name),
        )
    except (image.ImageError, BudgetError) as exc:
        raise click.ClickException(
            f'could not build the pipeline image: {exc}'
        ) from exc
    click.echo(f'[image] built {tag}')


def _build(
    spec: ImageSpec,
    tag: str,
    held: IO[str],
    *,
    worktree_root: str,
    egress_allow: tuple[str, ...],
    vm_budget: Ledger | None,
    name: str,
) -> None:
    """
    Build the image once its sandbox has room on the VM budget.

    :param spec: The pipeline's ``image:`` block.
    :param tag: The template name.
    :param held: The build lock, released here either way.
    :param worktree_root: Where the lock lives.
    :param egress_allow: Hosts the build may reach.
    :param vm_budget: The host's VM budget, or ``None`` for none.
    :param name: The build sandbox's name.
    :raises BudgetError: If the build sandbox can never fit.
    :raises image.ImageError: If the build fails.
    """
    room = contextlib.ExitStack()
    try:
        room.enter_context(vm_room.held(vm_budget, name, spec.memory))
    except BudgetError:
        image.release_build_lock(held)
        raise
    with room:
        image.ensure_image(
            tag=tag,
            spec=spec,
            name=name,
            egress=egress_allow,
            worktree_root=worktree_root,
            held=held,
        )


def refuse_unserved(config: PipelineConfig, service: str | None) -> None:
    """
    Refuse, through the sbx service, what it cannot do for a runner yet.

    The service makes the egress check's VM for a runner of its own
    user; image builds and the verify gate move to it next. Until then
    such a runner, which has no sbx of its own, could not finish a run
    with either, so it refuses before anything is spent.

    :param config: The parsed pipeline.
    :param service: The sbx service's socket, or ``None`` when this
        runner runs sbx itself.
    :raises click.ClickException: If the pipeline needs either.
    """
    if service is None:
        return
    needs = [
        block
        for block, used in (
            ('image:', config.image is not None),
            ('verify:', config.verify is not None),
        )
        if used
    ]
    if needs:
        raise click.ClickException(
            f'the sbx service cannot yet build images or run the verify '
            f'gate, and this pipeline has {" and ".join(needs)}. Until it '
            f'can, run this pipeline without --sbx-service, as the user '
            f'the server runs as.'
        )


def preflight_sbx(vm_budget: Ledger, access: SbxAccess) -> None:
    """
    Refuse to start unless the host is ready to create VMs.

    The sbx daemon must answer (#28), and the server must have
    published the host's VM budget, which every VM of the run waits
    for room on. A server that has not published one runs older code
    or another ``worktree_root``.

    Runs before anything else touches sbx. A stuck daemon otherwise
    shows up minutes later as a pipeline turn failing with
    ``runner_unavailable``, because ``sbx create`` never returned. That
    error does not name sbx, so the cause had to be diagnosed by hand.

    :param vm_budget: The ledger over ``--worktree-root``.
    :param access: How this runner reaches sbx: itself, or the sbx
        service.
    :raises SbxNotResponding: If ``sbx ls`` does not answer
        within the sbx probe's budget. The message says how to
        recover the daemon.
    :raises click.ClickException: If ``sbx`` cannot be run, or its
        listing fails, or the sbx service cannot be reached, or there
        is no VM budget (the message says to restart the server).
    """
    access.probe()
    try:
        vm_budget.budget()
    except BudgetError as exc:
        raise click.ClickException(str(exc)) from exc
