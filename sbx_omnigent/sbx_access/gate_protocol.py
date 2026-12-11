"""
The verify gate, as a runner and the sbx service say it to each other.

The branch is not in the request line. The runner packs it as a tar
and sends exactly :attr:`RunGate.size` bytes of it after the line, so
the service never reads a folder the runner controls: the runner owns
every folder on the way to its branch, and could swap one for a link
between a check and a read. The tar is opened only inside the gate's
VM.
"""

from __future__ import annotations

from typing import Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictFloat,
    StrictInt,
    StrictStr,
)

from sbx_omnigent.sbx_access.patterns import IMAGE, MAX_CPUS, MEMORY, SANDBOX

#: The largest branch the service takes: 4 GiB, as a tar.
MAX_BRANCH = 4 * 1024**3

#: The longest gate step program a request carries.
MAX_SCRIPT = 32 * 1024

#: The longest a gate step may run: a day.
MAX_GATE_S = 86400.0

#: The most of a step's whole output a reply carries: its end.
MAX_FULL_OUTPUT = 256 * 1024

#: A gate user, as ``verify.user`` takes it.
_USER = r'^[a-z_][a-z0-9_-]{0,31}$'


class RunGate(BaseModel):
    """
    Run the verify gate on the branch sent after the request line.

    What the gate's VM may reach is the operator's allowlist, which
    the service reads itself; a caller cannot name one.

    :param sandbox: The gate sandbox's name, the caller's to make (see
        :mod:`sbx_omnigent.sbx_access.names`).
    :param image: The image to make it from.
    :param script: The tests step's program.
    :param demo_script: The demonstration's program, run when the
        tests pass; ``None`` for none.
    :param cpus: CPUs for the sandbox; ``None`` for sbx's default.
    :param memory: Its memory; ``None`` for sbx's default.
    :param user: Who each step runs as; ``None`` for the image's
        default.
    :param timeout_s: How long each step may run.
    :param size: The bytes of the branch's tar that follow the line.
    """

    model_config = ConfigDict(frozen=True, extra='forbid')

    call: Literal['gate']
    sandbox: StrictStr = Field(pattern=SANDBOX)
    image: StrictStr = Field(pattern=IMAGE)
    script: StrictStr = Field(min_length=1, max_length=MAX_SCRIPT)
    demo_script: StrictStr | None = Field(
        default=None, min_length=1, max_length=MAX_SCRIPT
    )
    cpus: StrictInt | None = Field(default=None, ge=1, le=MAX_CPUS)
    memory: StrictStr | None = Field(default=None, pattern=MEMORY)
    user: StrictStr | None = Field(default=None, pattern=_USER)
    timeout_s: StrictFloat = Field(gt=0, le=MAX_GATE_S)
    size: StrictInt = Field(ge=1, le=MAX_BRANCH)


class GateStep(BaseModel):
    """
    One step the gate ran.

    :param label: Which step.
    :param exit_code: Its exit status; ``-1`` when it timed out.
    :param output: The end of its output, with the lines that name a
        failure kept.
    :param full_output: The end of its whole output, at most
        :data:`MAX_FULL_OUTPUT` characters.
    :param timed_out: Whether it ran out of time.
    """

    model_config = ConfigDict(frozen=True, extra='ignore')

    label: Literal['tests', 'demo']
    exit_code: StrictInt
    output: StrictStr
    full_output: StrictStr
    timed_out: StrictBool


class GateResult(BaseModel):
    """
    What the gate found.

    :param ok: Whether every step exited 0.
    :param exit_code: The failed step's exit status, else the last's.
    :param output: That step's output.
    :param timed_out: Whether that step ran out of time.
    :param steps: Each step, in order.
    """

    model_config = ConfigDict(frozen=True, extra='ignore')

    ok: StrictBool
    exit_code: StrictInt
    output: StrictStr
    timed_out: StrictBool
    steps: tuple[GateStep, ...] = Field(min_length=1, max_length=2)
