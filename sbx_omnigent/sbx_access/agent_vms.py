"""
Reading a caller's agent VMs for it.

The server makes and names agent VMs, so a VM's name says nothing about
whose it is. What does is what it mounts: the server mounts a node's
worktree, which lies under the run root of the project whose run it
is. So the service reads a VM only when ``sbx ls --json`` lists a
folder it mounts under the caller's run root.

The server resolves links in a worktree before mounting it, and sbx
lists the folder it mounted, so a link a runner left in its own run
root shows up as where it leads, never as the runner's.

Each read is a script the service holds (see
:mod:`sbx_omnigent.sbx_access.vm_reads`). The runner log is never sent:
only the phrase naming an authentication failure is, since a line of
the log can carry a token.
"""

from __future__ import annotations

import posixpath
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from sbx_omnigent.sbx_access.config import Caller, within
from sbx_omnigent.sbx_access.protocol import ReadVm, Reply
from sbx_omnigent.sbx_access.vm_reads import LocalReads, VmReads
from sbx_omnigent.sbx_access.workspaces import WorkspacesError, workspaces_of

#: The most characters of a pane a reply carries: its end, where the
#: prompt is.
MAX_TEXT = 256 * 1024

#: How sbx marks a folder mounted read-only.
_READ_ONLY = ':ro'


@dataclass(frozen=True)
class AgentVms:
    """
    What the service needs to read agent VMs.

    :param workspaces: The folders a sandbox mounts, or ``None`` when
        sbx lists no such sandbox.
    :param reads: The reads themselves.
    """

    workspaces: Callable[[str], tuple[str, ...] | None] = workspaces_of
    reads: VmReads = field(default_factory=LocalReads)


def read_vm(request: ReadVm, caller: Caller, vms: AgentVms) -> Reply:
    """
    Read one of the caller's agent VMs.

    :param request: The read.
    :param caller: Who asked.
    :param vms: The reading.
    :returns: What the read found; a reply with neither text nor
        versions found nothing. A refusal when the VM is not the
        caller's, or sbx cannot say what it mounts.
    """
    try:
        mounts = vms.workspaces(request.sandbox)
    except WorkspacesError as exc:
        return Reply(ok=False, error=str(exc))
    if mounts is None:
        return Reply(ok=False, error=f'sbx lists no {request.sandbox!r}')
    if not mounts_under(mounts, caller.run_root):
        return Reply(
            ok=False,
            error=(
                f'{request.sandbox!r} is not a VM of {caller.project!r}: '
                f'it mounts nothing under {caller.run_root}'
            ),
        )
    if request.what == 'versions':
        return Reply(ok=True, versions=vms.reads.versions(request.sandbox))
    if request.what == 'pane':
        text = vms.reads.pane(request.sandbox)
    else:
        text = vms.reads.auth_failure(request.sandbox)
    return Reply(ok=True, text=None if text is None else text[-MAX_TEXT:])


def mounts_under(mounts: Sequence[str], run_root: str) -> bool:
    """
    Whether any folder of *mounts* lies under *run_root*.

    :param mounts: The folders a VM mounts, as sbx lists them.
    :param run_root: The caller's run root.
    :returns: Whether one does. A folder not written plainly, with
        ``..`` or doubled slashes, counts as none.
    """
    for mount in mounts:
        path = mount.removesuffix(_READ_ONLY)
        if posixpath.normpath(path) == path and within(path, run_root):
            return True
    return False
