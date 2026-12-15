"""
The Google hosts an agy VM reaches, and which of them get the token.

An agy VM carries a placeholder token, and its own sbx secret swaps the
user's real Google token in for it on the hosts listed here (see
:mod:`sbx_omnigent.agy`). The same hosts are the VM's own allowlist
(see :mod:`sbx_omnigent.harness_egress`), so the VM reaches exactly the
APIs it authenticates to and no other Google service.
"""

from __future__ import annotations

import re

#: Hosts the swap secret is scoped to: the APIs agy authenticates to,
#: and nothing else (#130). Each agy VM's secret covers these hosts, so
#: a target here is one any process in that VM can reach with the
#: user's real Google token. They were ``**.googleapis.com`` and
#: ``*.googleapis.com``, which reached Storage, IAM, Secret Manager and
#: the rest.
#:
#: - Vertex AI, where the model runs: the global endpoint (agy 1.4.x)
#:   and the multi-region ones for ``agy_gcp_location`` ``us`` and
#:   ``eu`` (agy 1.1.16 calls ``aiplatform.us.rep`` for ``us``). Both
#:   agy builds construct exactly these three forms, plus
#:   ``<region>-aiplatform`` for a regional location, which this list
#:   does not cover: pass ``harvest --host`` for one.
#: - ``businessaicode``: the account's config, which agy fetches before
#:   a turn, in the same three forms as Vertex AI. Without it a turn
#:   fails before it starts: "fetching BAIC default config ... Approval
#:   required" (seen 2026-12-14, with the image's own agy).
#: - ``cloudcode-pa``: Code Assist, which agy 1.1.16 calls at start.
#: - ``www``: userinfo, for the account agy shows.
#:
#: Left out although agy VMs contact them: ``play`` (telemetry) and
#: ``storage`` (the agy update download), neither of which needs the
#: user's token.
SWAP_HOSTS: tuple[str, ...] = (
    'aiplatform.googleapis.com',
    'aiplatform.us.rep.googleapis.com',
    'aiplatform.eu.rep.googleapis.com',
    'businessaicode.googleapis.com',
    'businessaicode.us.rep.googleapis.com',
    'businessaicode.eu.rep.googleapis.com',
    'cloudcode-pa.googleapis.com',
    'www.googleapis.com',
)

#: Locations whose Vertex AI host is already in :data:`SWAP_HOSTS`.
_COVERED_LOCATIONS = frozenset({'us', 'eu', 'global'})

#: A GCP location, e.g. ``us-central1``.
_LOCATION_RE = re.compile(r'[a-z][a-z0-9]*(?:-[a-z0-9]+)*')


def swap_hosts_for(location: str | None) -> tuple[str, ...]:
    """
    The hosts an agy VM's swap secret covers, for its GCP location.

    :data:`SWAP_HOSTS`, plus ``<location>-aiplatform.googleapis.com``
    for a regional location, which is the Vertex AI host agy calls
    there. The multi-region and global locations need nothing extra.

    :param location: ``sandbox.sbx.agy_gcp_location``; ``None`` is the
        default, ``us``.
    :returns: The hosts.
    :raises ValueError: If *location* is not a GCP location name.
    """
    if location is None or location in _COVERED_LOCATIONS:
        return SWAP_HOSTS
    if not _LOCATION_RE.fullmatch(location):
        raise ValueError(f'not a GCP location: {location!r}')
    return (*SWAP_HOSTS, f'{location}-aiplatform.googleapis.com')

#: Hosts ``agy update`` reaches: the version check, then the download.
#: Measured with ``sbx policy log`` on 2026-10-25, updating the v0.19.1
#: image's agy 1.1.16 to 1.4.7; nothing else was contacted. Applied per
#: VM, to agy VMs only, and only with ``sbx.agy_update`` on. The updater
#: host is the one compiled into the image's agy, so a new image can
#: name another, and the update then fails loudly rather than quietly.
UPDATE_EGRESS: tuple[str, ...] = (
    'antigravity-cli-auto-updater-974169037036.us-central1.run.app',
    'storage.googleapis.com',
)
