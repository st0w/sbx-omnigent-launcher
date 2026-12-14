"""
A runner taking back a worktree its agents' VMs wrote in.

sbx writes what an agent VM changes as the sbx service's user, and the
runner cannot read it (see :mod:`sbx_omnigent.sbx_access.tree_share`).
Before the runner's git touches a tree a VM may have written, the
service gives the runner access to what is there.
"""

from __future__ import annotations

import click
from pydantic import ValidationError

from sbx_omnigent.sbx_access.host_client import Call
from sbx_omnigent.sbx_access.tree_protocol import ShareTree

#: What one share may take: a walk of every file in a worktree,
#: build output included.
SHARE_BUDGET_S = 600.0


class ShareRefused(click.ClickException):
    """The sbx service did not give the runner a tree."""


def share_through(call: Call, path: str) -> None:
    """
    Have the service give this runner access to a tree of its own.

    :param call: Sends a request to the service.
    :param path: The tree, under this runner's run root.
    :raises ShareRefused: If the path is not one the service takes, or
        it refused.
    :raises click.ClickException: If the service cannot be reached.
    """
    try:
        request = ShareTree(call='share-tree', path=path)
    except ValidationError as exc:
        raise ShareRefused(
            f'cannot ask the sbx service to share {path!r}: it takes an '
            'absolute path of plain names'
        ) from exc
    reply, _uid = call(request, SHARE_BUDGET_S)
    if not reply.ok:
        raise ShareRefused(f'the sbx service: {reply.error}')
