"""
The verify gate, run by the sbx service for a runner.

The gate's VM is guarded like every VM the service makes (see
:mod:`sbx_omnigent.sbx_access.vms`). The branch arrives as a tar after
the request line; it is written to a folder of the service's own and
copied into the VM, which mounts nothing of the host's. The service
never walks a folder of its caller's, nor unpacks what it sent.
"""

from __future__ import annotations

import os
import tempfile
from typing import Literal

from sbx_omnigent import egress, verify
from sbx_omnigent.sbx_access import names
from sbx_omnigent.sbx_access.config import Caller
from sbx_omnigent.sbx_access.gate_protocol import (
    MAX_FULL_OUTPUT,
    GateResult,
    GateStep,
    RunGate,
)
from sbx_omnigent.sbx_access.protocol import Reply
from sbx_omnigent.sbx_access.uploads import Upload, UploadError
from sbx_omnigent.sbx_access.vms import Vms, not_yours
from sbx_omnigent.vm_budget.record import BudgetError

#: What the service's VMs of the gate are named for.
KIND = 'verify'


def run_gate(
    request: RunGate, upload: Upload | None, caller: Caller, vms: Vms
) -> Reply:
    """
    Run the gate on the branch the caller sent.

    The name is checked and room taken over before a byte of the branch
    is read, so a refused caller never fills the service's disk.

    :param request: The gate.
    :param upload: The bytes after the request line; ``None`` for none.
    :param caller: Who asked.
    :param vms: The VM work.
    :returns: What the gate found, or why it could not run.
    """
    if not names.is_callers(request.sandbox, KIND, caller.project):
        return not_yours(request.sandbox, KIND, caller)
    if upload is None:
        return Reply(ok=False, error='the gate request carried no branch')
    try:
        allowlist = vms.allowlist()
        with (
            vms.made_for(caller.uid, request.sandbox, request.memory),
            tempfile.TemporaryDirectory(
                prefix='.sbx-gate-', dir=vms.scratch
            ) as folder,
        ):
            archive = os.path.join(folder, 'branch.tar')
            upload.save(archive, request.size)
            outcome = vms.gate(
                name=request.sandbox,
                archive=archive,
                script=request.script,
                demo_script=request.demo_script,
                image=request.image,
                egress=allowlist,
                timeout_s=request.timeout_s,
                cpus=request.cpus,
                memory=request.memory,
                user=request.user,
            )
    except (
        egress.PolicyError, BudgetError, UploadError, verify.VerifyError,
        OSError,
    ) as exc:
        return Reply(ok=False, error=str(exc))
    return Reply(ok=True, gate=result_of(outcome))


def result_of(outcome: verify.VerifyOutcome) -> GateResult:
    """
    The gate's outcome as a reply carries it.

    :param outcome: What the gate found.
    :returns: It, each step's whole output cut to its end.
    """
    return GateResult(
        ok=outcome.ok,
        exit_code=outcome.exit_code,
        output=outcome.output,
        timed_out=outcome.timed_out,
        steps=tuple(
            GateStep(
                label=_label(step.label),
                exit_code=step.exit_code,
                output=step.output,
                full_output=_end_of(step.full_output),
                timed_out=step.timed_out,
            )
            for step in outcome.steps
        ),
    )


def _label(label: str) -> Literal['tests', 'demo']:
    """:returns: *label*, which the gate only ever sets to a step's."""
    return 'demo' if label == 'demo' else 'tests'


def _end_of(text: str) -> str:
    """
    The end of a step's whole output, saying how much was cut.

    :param text: The output.
    :returns: Its last :data:`MAX_FULL_OUTPUT` characters, after a line
        saying how many came before them.
    """
    if len(text) <= MAX_FULL_OUTPUT:
        return text
    cut = len(text) - MAX_FULL_OUTPUT
    return f'[the first {cut:,} characters cut]\n' + text[cut:]
