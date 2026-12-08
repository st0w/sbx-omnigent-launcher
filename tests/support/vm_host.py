"""A host of a fixed size, for tests that start a sandbox config.

The server works the VM budget out from the host's memory, which
differs from one machine to the next. A test that starts a config with
a ``worktree_root`` must not pass or fail by the machine it runs on.
"""

from __future__ import annotations

import os
import unittest
from unittest import mock

from sbx_omnigent.vm_budget.listing import Listing
from sbx_omnigent.vm_budget.sizes import GIB


def pretend_host_memory(case: unittest.TestCase, gib: int = 64) -> None:
    """
    Make the host report *gib* GiB for the rest of *case*'s test.

    :param case: The running test.
    :param gib: The host's memory, in GiB.
    """
    patcher = mock.patch(
        'sbx_omnigent.vm_budget.sizes.host_memory', return_value=gib * GIB
    )
    patcher.start()
    case.addCleanup(patcher.stop)


def mine(*names: str) -> Listing:
    """
    A listing of this user's sandboxes, as this user's sbx gives it.

    :param names: The sandboxes.
    :returns: The listing.
    """
    return Listing(os.geteuid(), frozenset(names))
