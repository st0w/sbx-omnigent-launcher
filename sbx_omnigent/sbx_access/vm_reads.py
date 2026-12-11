"""
What a runner reads from its agents' VMs, and how it reads it here.

Three reads, each a fixed script run with ``sbx exec``: the TUI pane
(:mod:`sbx_omnigent.pane`), the harness CLI versions
(:mod:`sbx_omnigent.harness_versions`) and the authentication failure
the guest's runner log shows (:mod:`sbx_omnigent.guest_log`). Each runs
on a path where something has already gone wrong, or only to warn, so
none of them ever raises: what cannot be read is reported as nothing.

A runner that does not run sbx itself has the sbx service do them; see
:mod:`sbx_omnigent.sbx_access.agent_vms`.
"""

from __future__ import annotations

from typing import Protocol

from sbx_omnigent import guest_log, harness_versions, pane


class VmReads(Protocol):
    """The reads a runner makes of an agent's VM; none raises."""

    def pane(self, sandbox: str) -> str | None:
        """The VM's TUI pane, or ``None`` when there is none."""

    def versions(self, sandbox: str) -> dict[str, str]:
        """The VM's harness CLI versions; empty when none were read."""

    def auth_failure(self, sandbox: str) -> str | None:
        """The authentication failure its runner log shows, if any."""


class LocalReads:
    """
    The reads, made with this process's own sbx.

    Each looks its module's function up when called, so a test that
    patches the module patches this too.
    """

    def pane(self, sandbox: str) -> str | None:
        """
        :param sandbox: The VM's name.
        :returns: Its pane, or ``None``; see
            :func:`sbx_omnigent.pane.capture_pane`.
        """
        try:
            return pane.capture_pane(sandbox)
        except Exception:
            return None

    def versions(self, sandbox: str) -> dict[str, str]:
        """
        :param sandbox: The VM's name.
        :returns: ``{cli: version}``; see
            :func:`sbx_omnigent.harness_versions.read_versions`.
        """
        try:
            return harness_versions.read_versions(sandbox)
        except Exception:
            return {}

    def auth_failure(self, sandbox: str) -> str | None:
        """
        :param sandbox: The VM's name.
        :returns: The phrase from :data:`guest_log.AUTH_SIGNALS` its
            runner log shows, never a line of the log, or ``None``.
        """
        try:
            return guest_log.auth_failure(guest_log.read_runner_log(sandbox))
        except Exception:
            return None
