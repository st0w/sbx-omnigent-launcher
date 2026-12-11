"""
A branch, as a runner sends it to the sbx service for the gate.

The runner packs the clean clone as a tar, links kept as links, with
its own access to its own files: the service never reads them. What
the service sends back is turned into the outcome the gate reads.
"""

from __future__ import annotations

import os
import stat
import tarfile
from typing import BinaryIO

from pydantic import ValidationError

from sbx_omnigent import sbx_cli, verify
from sbx_omnigent.gate_job import GateJob
from sbx_omnigent.sbx_access.gate_protocol import (
    MAX_BRANCH,
    MAX_SCRIPT,
    GateResult,
    RunGate,
)
from sbx_omnigent.sbx_access.patterns import MAX_CPUS


def pack(workspace: str, out: BinaryIO, limit: int = MAX_BRANCH) -> int:
    """
    Write *workspace* to *out* as a tar.

    Links are kept as links, never followed, as ``cp -a`` keeps them
    for a gate that mounts the branch. A clone whose files alone pass
    *limit* is refused before any of it is packed.

    :param workspace: The clean clone of the branch.
    :param out: An empty file, written from its start.
    :param limit: The largest tar the service takes.
    :returns: The tar's size in bytes.
    :raises VerifyError: If it is larger than *limit*, or the clone
        cannot be read.
    """
    try:
        if _files_size(workspace) > limit:
            raise _too_big(workspace, limit)
        with tarfile.open(
            fileobj=out, mode='w', format=tarfile.PAX_FORMAT
        ) as tar:
            tar.add(workspace, arcname='.', recursive=True)
        out.flush()
    except OSError as exc:
        raise verify.VerifyError(
            f'could not pack the branch at {workspace} for the gate: '
            f'{exc}'
        ) from exc
    size = out.tell()
    if size > limit:
        raise _too_big(workspace, limit)
    return size


def _too_big(workspace: str, limit: int) -> verify.VerifyError:
    """
    :returns: The refusal of a branch larger than the service takes.
    """
    return verify.VerifyError(
        f'the branch at {workspace} is larger than the '
        f'{limit / 1024**3:g} GiB the sbx service takes for the gate'
    )


def _files_size(workspace: str) -> int:
    """
    The bytes of the regular files under *workspace*, links unfollowed.

    :param workspace: The clone.
    :returns: Their sum.
    :raises OSError: If the clone cannot be read.
    """
    total = 0

    def fail(exc: OSError) -> None:
        raise exc

    for folder, _dirs, files in os.walk(workspace, onerror=fail):
        for name in files:
            info = os.lstat(os.path.join(folder, name))
            if stat.S_ISREG(info.st_mode):
                total += info.st_size
    return total


def gate_budget_s(job: GateJob) -> float:
    """
    The longest the sbx service may take over *job*.

    :param job: The gate.
    :returns: Seconds: making the VM, copying the branch in, each
        step, and removing it.
    """
    steps = 2 if job.demo_script else 1
    return (
        2 * sbx_cli.CREATE_TIMEOUT_S
        + 3 * sbx_cli.MANAGE_TIMEOUT_S
        + steps * (job.timeout_s + verify.EXEC_MARGIN_S)
    )


def outcome_of(result: GateResult, job: GateJob) -> verify.VerifyOutcome:
    """
    The outcome of a gate the service ran.

    :param result: What its reply says.
    :param job: The gate that was asked for, which names each step's
        program.
    :returns: The outcome, as a gate this runner ran would give it.
    """
    commands = {'tests': job.script, 'demo': job.demo_script or ''}
    return verify.VerifyOutcome(
        ok=result.ok,
        exit_code=result.exit_code,
        output=result.output,
        timed_out=result.timed_out,
        steps=tuple(
            verify.StepOutcome(
                label=step.label,
                command=commands[step.label],
                exit_code=step.exit_code,
                output=step.output,
                timed_out=step.timed_out,
                full_output=step.full_output,
            )
            for step in result.steps
        ),
    )


def gate_request(name: str, job: GateJob, size: int) -> RunGate:
    """
    The gate's request, checked against what the service takes.

    :param name: The gate's sandbox name.
    :param job: The gate.
    :param size: The bytes of the branch's tar.
    :returns: The request.
    :raises VerifyError: If the service would refuse it, naming its
        limits rather than a field.
    """
    try:
        return RunGate(
            call='gate', sandbox=name, image=job.image, script=job.script,
            demo_script=job.demo_script, cpus=job.cpus, memory=job.memory,
            user=job.user, timeout_s=float(job.timeout_s), size=size,
        )
    except ValidationError as exc:
        raise verify.VerifyError(
            f'the sbx service cannot run this gate: it takes an image '
            f'reference, a plain user name, each step at most '
            f'{MAX_SCRIPT // 1024} KiB of shell, at most a day per step '
            f'and at most {MAX_CPUS} CPUs'
        ) from exc
