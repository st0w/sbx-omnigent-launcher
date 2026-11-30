"""The pre-publish verification gate's settings (``verify:``)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class VerifySpec:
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

    command: str
    setup: str | None = None
    demo: str | None = None
    coverage_min: float | None = None
    timeout_s: float = 1800.0
    image: str | None = None
    cpus: int | None = None
    memory: str | None = None
    user: str | None = None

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
