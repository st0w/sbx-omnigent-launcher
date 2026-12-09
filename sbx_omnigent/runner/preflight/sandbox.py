"""The sbx CLI and the pipeline image, ready before a run."""

from __future__ import annotations

import click

from sbx_omnigent import image
from sbx_omnigent.pipeline.model import PipelineConfig
from sbx_omnigent.runner import vm_room
from sbx_omnigent.sbx_access.access import SbxAccess
from sbx_omnigent.vm_budget.ledger import Ledger
from sbx_omnigent.vm_budget.record import BudgetError


def ensure_pipeline_image(
    config: PipelineConfig,
    access: SbxAccess,
    vm_budget: Ledger | None = None,
) -> str | None:
    """
    Make sure the pipeline's image exists before any turn (#38).

    Built once per recipe: the template's name is a fingerprint of the
    recipe, so an unchanged one is reused and a changed one is a new
    build. Whoever builds it names it: this runner, or the sbx service
    for a runner of its own user, whose plugins go into the image. The
    run's agent VMs boot it because the runner records that name in the
    run's folder (:mod:`sbx_omnigent.run_image`), so a run of another
    pipeline on the same server boots its own.

    :param config: The parsed pipeline; no ``image:`` does nothing.
    :param access: How this runner reaches sbx. The build sandbox is
        scoped by the operator's allowlist wherever it runs.
    :param vm_budget: The host's VM budget, which the build sandbox
        waits for room on; ``None`` for none.
    :returns: The image's tag, or ``None`` without ``image:``.
    :raises click.ClickException: If the image cannot be checked for or
        built.
    """
    spec = config.image
    if spec is None:
        return None
    try:
        status = access.image_status(config.name, spec)
        if status.built:
            click.echo(f'[image] using {status.tag}')
            return status.tag
        click.echo(
            f'[image] building {status.tag} from {spec.base}: runs '
            f'image.setup once per recipe (often 10-20 minutes); later '
            f'runs reuse it.'
        )
        name = access.box_name('image-build', config.name)
        with vm_room.held(vm_budget, name, spec.memory, access=access):
            tag = access.build_image(
                name=name, pipeline=config.name, spec=spec
            )
    except (image.ImageError, BudgetError) as exc:
        raise click.ClickException(
            f'could not build the pipeline image: {exc}'
        ) from exc
    click.echo(f'[image] built {tag}')
    return tag


def refuse_unserved(config: PipelineConfig, service: str | None) -> None:
    """
    Refuse, through the sbx service, what it cannot do for a runner yet.

    The service makes the egress check's VM and builds the pipeline
    image for a runner of its own user; the verify gate moves to it
    next. Until then such a runner, which has no sbx of its own, could
    not finish a run with a gate, so it refuses before anything is
    spent.

    :param config: The parsed pipeline.
    :param service: The sbx service's socket, or ``None`` when this
        runner runs sbx itself.
    :raises click.ClickException: If the pipeline has a gate.
    """
    if service is not None and config.verify is not None:
        raise click.ClickException(
            'the sbx service cannot yet run the verify gate, and this '
            'pipeline has verify:. Until it can, run this pipeline '
            'without --sbx-service, as the user the server runs as.'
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
