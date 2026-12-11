"""
The host folders each sandbox mounts, as ``sbx ls --json`` lists them.

The service reads an agent's VM for a caller only when the VM mounts a
folder under the caller's run root (see
:mod:`sbx_omnigent.sbx_access.agent_vms`), and this is where it learns
what a VM mounts. The listing is another program's output, so keys it
adds are ignored; what is read must still have the shape below, or
nothing is trusted.

Seen with sbx 0.46 (2026-12-10)::

    {"sandboxes": [{"name": "...", "status": "stopped",
                    "workspaces": ["/path/to/folder"], ...}]}
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, StrictStr, ValidationError

from sbx_omnigent import sbx_cli


class WorkspacesError(Exception):
    """sbx could not say what a sandbox mounts."""


class _Listed(BaseModel):
    """One sandbox of the listing."""

    model_config = ConfigDict(frozen=True, extra='ignore')

    name: StrictStr
    workspaces: tuple[StrictStr, ...] = ()


class _Listing(BaseModel):
    """The whole listing."""

    model_config = ConfigDict(frozen=True, extra='ignore')

    sandboxes: tuple[_Listed, ...] | None = None


def workspaces_of(
    sandbox: str, runner: sbx_cli.Runner | None = None
) -> tuple[str, ...] | None:
    """
    The folders *sandbox* mounts, as sbx lists them.

    :param sandbox: The sandbox's name.
    :param runner: Subprocess runner; ``None`` means ``subprocess.run``.
    :returns: Them, in sbx's order and spelling (a read-only one may
        carry ``:ro``), or ``None`` when sbx lists no such sandbox.
    :raises WorkspacesError: If sbx cannot list its sandboxes, or the
        listing is not one this reads.
    """
    try:
        proc = sbx_cli.run(
            ['sbx', 'ls', '--json'],
            timeout_s=sbx_cli.PROBE_TIMEOUT_S,
            runner=runner,
        )
    except (OSError, sbx_cli.SbxNotResponding) as exc:
        raise WorkspacesError(f'cannot list sandboxes: {exc}') from exc
    if proc.returncode != 0:
        raise WorkspacesError(
            f'`sbx ls --json` failed (rc={proc.returncode}): '
            f'{(proc.stderr or "").strip()}'
        )
    try:
        listing = _Listing.model_validate_json(proc.stdout or '{}')
    except ValidationError as exc:
        raise WorkspacesError(
            '`sbx ls --json` printed a listing this cannot read'
        ) from exc
    for listed in listing.sandboxes or ():
        if listed.name == sandbox:
            return listed.workspaces
    return None
