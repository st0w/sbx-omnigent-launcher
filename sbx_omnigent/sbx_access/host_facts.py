"""
What a runner reads about the host sbx runs on, and how it reads it.

The disk check and the disk metrics need the free space where sbx keeps
its VM images, and the images it holds; an agy pipeline needs to know
whether the harvester that keeps agy's token fresh is running, and how
fresh the token is. All of that lives with the user who runs sbx: under
its home, in its sbx store and its ``~/.sbx-swarm``. A runner that runs
sbx itself reads it there. A runner of its own user asks the sbx service
(see :mod:`sbx_omnigent.sbx_access.host_client`), and never starts a
harvester, which would run as a user with no sbx.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Protocol

from sbx_omnigent import agy, orphans


class HostFacts(Protocol):
    """The facts about sbx's host a runner reads."""

    def free_bytes(self) -> int:
        """Bytes free where sbx keeps its VM images."""

    def store_layers(self) -> tuple[int, int]:
        """The VM images sbx holds, and the bytes they allocate."""

    def leaked(self) -> str | None:
        """A sentence naming leaked VM images, if any."""

    def harvest_age_s(self) -> float | None:
        """Seconds since agy's token was last harvested."""

    def harvester_running(self) -> bool:
        """Whether agy's token harvester is running."""


class LocalHost:
    """
    The facts, read by the user who runs sbx.

    Each looks its module's function up when called, so a test that
    patches the module patches this too.
    """

    def free_bytes(self) -> int:
        """
        :returns: Bytes free on the filesystem of this user's home,
            where sbx keeps its VM images.
        :raises OSError: If it cannot be measured.
        """
        return shutil.disk_usage(Path.home()).free

    def store_layers(self) -> tuple[int, int]:
        """
        :returns: See :func:`sbx_omnigent.orphans.layer_bytes`;
            ``(0, 0)`` when unknown.
        """
        return orphans.layer_bytes()

    def leaked(self) -> str | None:
        """
        :returns: See :func:`sbx_omnigent.orphans.orphan_advice`.
        """
        return orphans.orphan_advice()

    def harvest_age_s(self) -> float | None:
        """
        :returns: See :func:`sbx_omnigent.agy.harvest_age_s`.
        """
        return agy.harvest_age_s()

    def harvester_running(self) -> bool:
        """
        :returns: See :func:`sbx_omnigent.agy.harvester_running`.
        """
        return agy.harvester_running()
