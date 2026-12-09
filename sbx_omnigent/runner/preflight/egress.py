"""The operator's egress allowlist, checked before any VM starts."""

from __future__ import annotations

import click

from sbx_omnigent import egress
from sbx_omnigent.defaults import DEFAULT_HOST_IMAGE
from sbx_omnigent.pipeline.model import PipelineConfig
from sbx_omnigent.runner import vm_room
from sbx_omnigent.sbx_access.access import SbxAccess
from sbx_omnigent.vm_budget.ledger import Ledger
from sbx_omnigent.vm_budget.record import BudgetError


def read_operator_egress(
    config: PipelineConfig, worktree_root: str
) -> tuple[str, ...] | None:
    """
    Read the operator's allowlist, for the verify gate and the image.

    The runner is a separate process from the server and never saw its
    config, so the gate got the built-in default whatever the operator
    had set, including ``[]`` (#41). The server publishes its resolved
    ``sandbox.sbx.egress_allow`` at startup (see
    :func:`sbx_omnigent.egress.publish_policy`).

    :param config: The parsed pipeline.
    :param worktree_root: The runner's ``--worktree-root``, which must
        be the server's ``sbx.worktree_root``.
    :returns: The operator's allowlist, or ``None`` when the pipeline
        has no ``verify:`` gate to give it to and no ``image:`` to
        build with it. The ``egress:`` check reads it where it runs:
        here, or in the sbx service.
    :raises click.ClickException: If the list is missing or unreadable:
        a gate run on a guessed allowlist is what this replaces.
    """
    if config.verify is None and config.image is None:
        return None
    try:
        return egress.read_policy(worktree_root)
    except egress.PolicyError as exc:
        raise click.ClickException(str(exc)) from exc


def preflight_egress(
    config: PipelineConfig,
    access: SbxAccess,
    *,
    run_id: str,
    vm_budget: Ledger | None = None,
) -> None:
    """
    Refuse a run whose VMs cannot reach a host it declares.

    Every gap entry in the default allowlist was added after a live run
    failed mid-campaign for want of it (#41). A pipeline that declares
    ``egress:`` has those hosts checked by sbx's own authorizer, in a
    short-lived sandbox scoped like the gate, before any turn.

    :param config: The parsed pipeline; no ``egress:`` checks nothing.
    :param access: How this runner reaches sbx; the check is scoped by
        the operator's allowlist wherever it runs.
    :param run_id: The run id, for the check sandbox's name.
    :param vm_budget: The host's VM budget, which the check sandbox
        waits for room on; ``None`` for none.
    :raises click.ClickException: If a host is denied, or the check
        cannot run.
    """
    if not config.egress:
        return
    n = len(config.egress)
    click.echo(
        f'[egress] checking {n} declared host(s) in a short-lived '
        f"sandbox scoped like this run's VMs..."
    )
    # The pipeline image's base, not the image: it may not be built yet,
    # and the build itself needs these hosts.
    image_ref = (
        (config.image.base if config.image else None)
        or (config.verify.image if config.verify else None)
        or DEFAULT_HOST_IMAGE
    )
    try:
        name = access.box_name('egress-check', run_id)
        with vm_room.held(
            vm_budget, name, egress.CHECK_MEMORY, access=access
        ):
            verdicts = access.check_egress(
                name=name, hosts=config.egress, image=image_ref
            )
    except (egress.EgressCheckError, BudgetError) as exc:
        raise click.ClickException(
            f'could not check the declared egress hosts: {exc}'
        ) from exc
    denied = [v for v in verdicts if not v.allowed]
    if denied:
        lines = '\n'.join(f'  - {v.host}: {v.reason}' for v in denied)
        raise click.ClickException(
            f'{len(denied)} of {n} declared egress host(s) are not '
            f"allowed for this run's VMs:\n{lines}\n"
            f"Add them to 'sandbox.sbx.egress_allow' in the server "
            f'config and restart the server (a non-empty list replaces '
            f'the default, so keep the default entries you still need), '
            f'or drop them from egress: if the pipeline no longer needs '
            f'them.'
        )
    click.echo(f'[egress] all {n} declared host(s) are allowed.')
