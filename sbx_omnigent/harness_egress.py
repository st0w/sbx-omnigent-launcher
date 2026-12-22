"""The hosts one harness's VM may reach beyond the shared allowlist.

Applied per VM, never added to the shared allowlist, so a Claude VM
cannot reach Codex's auth hosts or Google's model APIs, and a Codex VM
cannot reach Google's.

An agy VM's model hosts used to be left to a machine-wide sbx rule
(``*.googleapis.com``, which the agy docs told the operator to add).
A host without that rule refused every agy turn: the first agy judge on
a server set up with only scoped rules failed with ``Approval required
for aiplatform.googleapis.com:443``. They are the hosts its swap secret
covers (see :mod:`sbx_omnigent.google_hosts`), so the VM can reach
exactly the APIs it authenticates to and no other Google service.
"""

from __future__ import annotations

from sbx_omnigent import codex
from sbx_omnigent.agy_install import PIN_EGRESS
from sbx_omnigent.google_hosts import UPDATE_EGRESS, swap_hosts_for


def harness_egress(
    credential: str | None,
    *,
    agy_location: str | None,
    agy_update: bool,
    agy_pinned: bool = False,
) -> tuple[str, ...]:
    """
    The hosts one VM needs beyond the shared allowlist.

    :param credential: The VM's credential kind from its sentinel:
        ``'codex'``, ``'agy'``, or ``None`` for Claude.
    :param agy_location: ``sandbox.sbx.agy_gcp_location``, which names
        agy's Vertex AI host.
    :param agy_update: Whether agy VMs replace agy at boot, which needs
        the hosts of its download too.
    :param agy_pinned: Whether that is one pinned release, from agy's
        GitHub releases, rather than ``agy update``'s newest.
    :returns: Codex's auth hosts for a Codex VM; agy's model hosts, and
        its download's hosts when replacing it, for an agy VM; none for
        Claude.
    :raises ValueError: If *agy_location* is not a GCP location name.
    """
    if credential == 'codex':
        return codex.CODEX_EGRESS
    if credential != 'agy':
        return ()
    hosts = swap_hosts_for(agy_location)
    if not agy_update:
        return hosts
    return (*hosts, *(PIN_EGRESS if agy_pinned else UPDATE_EGRESS))
