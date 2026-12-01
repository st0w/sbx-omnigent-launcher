"""The pre-publish verification gate's settings (``verify:``)."""

from __future__ import annotations

import re
from typing import Annotated

from pydantic import BeforeValidator, Field, model_validator

from sbx_omnigent.pipeline.schema import (
    FileModel,
    Memory,
    Percent,
    PositiveInt,
    PositiveNumber,
    Shell,
    Text,
    block_error,
    field_error,
)

#: A plain username: what ``useradd`` accepts by default, and nothing
#: ``sbx exec -u`` would read as a uid or a ``user:group`` pair.
_GATE_USER_RE = re.compile(r'[a-z_][a-z0-9_-]{0,31}')


def _gate_user(value: object) -> str:
    """
    Validate ``verify.user``, the user the gate's steps run as.

    :param value: The raw field.
    :returns: The username.
    :raises PydanticCustomError: If it is root, uid 0, or not a plain
        username.
    """
    if value in ('root', '0') or (type(value) is int and value == 0):
        raise field_error(
            'must not be root: leave it unset to run the gate as root, or '
            'name the ordinary user the image creates'
        )
    if not isinstance(value, str) or not _GATE_USER_RE.fullmatch(value):
        raise field_error(
            'must be a plain username: lowercase letters, digits, _ and -, '
            'starting with a letter or _, at most 32 characters; no uid '
            'and no group'
        )
    return value


class VerifySpec(FileModel):
    """
    The mechanical pre-publish gate (``verify:``).

    :param command: Shell program run in a disposable sandbox on the
        branch about to publish. Exit 0 publishes; anything else does
        not. Language-agnostic by design — the launcher never learns
        what a test or a coverage report is, only what 0 means.
    :param demo: Optional command run after *command* passes, in the
        same sandbox. Its captured output goes into the pull request as
        the proof that the built thing actually RUNS — a passing suite
        shows the code satisfies its tests, not that a reviewer can see
        it work. A non-zero exit fails the gate.

        A demonstration is expected to be HERMETIC: it stands up
        whatever it needs inside the sandbox — a database, a TLS server,
        fixtures — so it proves real sockets, a real handshake and real
        queries without reaching a live endpoint or holding a
        credential, and reproduces identically for whoever reads the
        pull request.
    :param setup: SHELL run in the gate's sandbox before *command*, to
        install whatever the command needs in a fresh VM. Distinct from
        the pipeline's top-level ``setup:`` on purpose: that one is
        PROSE relayed into agent turns ("This VM has no Rust toolchain
        preinstalled. Install one before you do anything else: ..."),
        and pasting it into a shell produced ``sh: 2: This: not found``
        — a gate that could never run, whose exit 127 was then blamed on
        the branch and closed by re-driving a writer three times. An
        empty string states that *command* needs no prologue.
    :param cpus: CPUs the gate's sandbox gets; ``None`` leaves sbx's
        default, which is EVERY host CPU.
    :param memory: Memory limit for the gate's sandbox (e.g.
        ``"8g"``); ``None`` leaves sbx's default of half the host.

        These exist because the gate builds its own sandbox rather than
        going through the server, so the server's per-sandbox limits do
        not reach it — and the defaults are actively hostile to a build:
        a guest that sees every host CPU runs that many compile and
        link jobs at once inside a guest capped at half the host's
        memory. Observed live: the gate's linker was killed while the
        same branch built and tested cleanly in a capped agent VM, and
        the runner read that as the BRANCH failing and re-drove a writer
        to "fix" it.
    :param coverage_min: Substituted for every ``{coverage_min}`` in
        *command*, so the threshold lives in one place. ``None`` when
        the command carries no placeholder.
    :param timeout_s: Budget for the command; overrunning fails the
        gate (a suite that never terminates is the branch's problem).
    :param image: Template image for the verification sandbox;
        ``None`` uses the launcher's default host image.
    :param user: The user every gate step runs as (``sbx exec -u``),
        ``setup`` included; ``None`` keeps the image's default, root.

        The gate runs code an agent has just written, and needs no more
        than an ordinary user. Root also tests something else: it skips
        file-permission checks and takes root-only branches, which CI
        and production never do. Live, a Postgres test fixture saw euid
        0 and started the cluster as ``postgres`` through ``runuser``,
        which could not open the branch's copy under ``/root``, so 553
        tests errored in setup and coverage fell below the floor. The
        image must create this user with a home directory.
    """

    command: Text
    setup: Shell | None = None
    demo: Text | None = None
    coverage_min: Percent | None = None
    timeout_s: PositiveNumber = Field(
        default=1800.0, validation_alias='timeout'
    )
    image: Text | None = None
    cpus: PositiveInt | None = None
    memory: Memory | None = None
    user: Annotated[str, BeforeValidator(_gate_user)] | None = None

    @model_validator(mode='after')
    def _threshold_for_placeholder(self) -> VerifySpec:
        """
        Refuse a ``{coverage_min}`` with no value to put in it.

        It would otherwise reach the shell as a literal brace and fail
        cryptically inside a microVM.

        :returns: The spec.
        :raises PydanticCustomError: If a command uses the placeholder
            and ``coverage_min`` is unset.
        """
        if self.coverage_min is None and '{coverage_min}' in (
            self.command + (self.demo or '')
        ):
            raise block_error(
                'command uses {coverage_min} but coverage_min is not set'
            )
        return self

    def rendered(self) -> str:
        """
        The gate command with ``{coverage_min}`` substituted.

        :returns: The command as it will run.
        """
        return self._render(self.command)

    def rendered_demo(self) -> str | None:
        """
        The demonstration command, substituted; ``None`` when unset.

        :returns: The command as it will run, or ``None``.
        """
        return self._render(self.demo) if self.demo else None

    def _render(self, text: str) -> str:
        """
        Substitute ``{coverage_min}`` into a command.

        Deliberately a literal replace, NOT ``str.format`` — a real
        shell command is full of braces (``${VAR}``, ``awk '{print}'``)
        and formatting one would corrupt it or raise.
        """
        if self.coverage_min is None:
            return text
        pretty = (
            f'{self.coverage_min:g}'
            if self.coverage_min % 1
            else f'{int(self.coverage_min)}'
        )
        return text.replace('{coverage_min}', pretty)
