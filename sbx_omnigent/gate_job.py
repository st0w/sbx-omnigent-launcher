"""
One run of the verify gate, apart from where it runs.

A runner of the server's user makes the gate's VM itself, with the
branch mounted. A runner of its own user has the sbx service make it
(see :meth:`sbx_omnigent.sbx_access.client.ServiceAccess.run_gate`);
both run the same job.
"""

from __future__ import annotations

from dataclasses import dataclass

from sbx_omnigent import verify
from sbx_omnigent.verify_spec import VerifySpec


@dataclass(frozen=True)
class GateJob:
    """
    What the gate runs, and in what.

    :param script: The tests step's program (see
        :func:`sbx_omnigent.verify.build_script`).
    :param demo_script: The demonstration's, or ``None`` for none.
    :param image: The image the gate's VM boots.
    :param egress: What a gate this runner makes may reach. A gate
        the sbx service makes gets the operator's allowlist, which the
        service reads itself, so a runner cannot widen it.
    :param cpus: CPUs for the VM; ``None`` for sbx's default.
    :param memory: Its memory; ``None`` for sbx's default.
    :param user: Who each step runs as; ``None`` for the image's
        default.
    :param timeout_s: How long each step may run.
    """

    script: str
    demo_script: str | None
    image: str
    egress: tuple[str, ...]
    cpus: int | None
    memory: str | None
    user: str | None
    timeout_s: float


def job_for(
    spec: VerifySpec, *, image: str, egress: tuple[str, ...]
) -> GateJob:
    """
    The job a pipeline's ``verify:`` block asks for.

    :param spec: The block.
    :param image: The image the gate boots.
    :param egress: What a gate the runner makes may reach.
    :returns: The job.
    """
    demo = spec.rendered_demo()
    return GateJob(
        # spec.setup, NOT config.setup: the latter is prose addressed
        # to an agent and is not runnable (see verify.build_script).
        script=verify.build_script(spec.setup, spec.rendered()),
        demo_script=verify.build_script(spec.setup, demo) if demo else None,
        image=image,
        egress=egress,
        # The gate builds its own sandbox, so the SERVER's per-sandbox
        # limits never reach it: these are the only way it gets any.
        cpus=spec.cpus,
        memory=spec.memory,
        user=spec.user,
        timeout_s=spec.timeout_s,
    )


def run_here(name: str, workspace: str, job: GateJob) -> verify.VerifyOutcome:
    """
    Run *job* in a VM this process makes, with *workspace* mounted.

    :param name: The VM's name.
    :param workspace: The clean clone of the branch.
    :param job: The gate.
    :returns: What the gate found.
    :raises VerifyError: If the gate cannot run.
    """
    return verify.run_verification(
        name=name,
        workspace=workspace,
        script=job.script,
        demo_script=job.demo_script,
        image=job.image,
        egress=job.egress,
        cpus=job.cpus,
        memory=job.memory,
        user=job.user,
        timeout_s=job.timeout_s,
    )
