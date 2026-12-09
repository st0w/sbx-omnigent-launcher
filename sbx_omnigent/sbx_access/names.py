"""
The names of the VMs the sbx service makes for its callers.

Each is ``<kind>-<project>-<rest>``, so a caller can only name a VM of
its own project, and nobody reading ``sbx ls`` has to guess whose a VM
is. A random suffix keeps a name no other run, nor a VM a killed run
left behind, can hold.
"""

from __future__ import annotations

import re
import secrets

from sbx_omnigent.pipeline.model import _sanitize

#: The longest sandbox name made, kept well under sbx's limit.
NAME_MAX = 56

#: Hex characters of the random suffix.
_SUFFIX_BYTES = 3

#: What may follow a name's prefix.
_REST = re.compile(r'[a-z0-9](?:[a-z0-9-]*[a-z0-9])?')


def box_name(kind: str, *parts: str) -> str:
    """
    A unique sbx name for a VM of *kind*.

    The stem is cut to fit before the suffix is added, so the suffix
    survives; a project is short enough (see
    :mod:`sbx_omnigent.sbx_access.config`) that it survives too.

    :param kind: What the VM is for, e.g. ``"egress-check"``.
    :param parts: The rest of the stem, e.g. the project and run id.
    :returns: e.g. ``"egress-check-alpha-run-1-3fa2c1"``.
    """
    suffix = secrets.token_hex(_SUFFIX_BYTES)
    stem = '-'.join([kind, *map(_sanitize, parts)])
    cut = stem[: NAME_MAX - len(suffix) - 1].rstrip('-')
    return f'{cut}-{suffix}'


def is_callers(name: str, kind: str, project: str) -> bool:
    """
    Whether *name* is one a caller of *project* may have made.

    :param name: The sandbox name a request carries.
    :param kind: The kind of VM the request makes.
    :param project: The caller's project.
    :returns: Whether it is ``<kind>-<project>-<rest>``, short enough,
        with nothing in it sbx could read as anything but a name.
    """
    prefix = f'{kind}-{project}-'
    return (
        len(name) <= NAME_MAX
        and name.startswith(prefix)
        and _REST.fullmatch(name[len(prefix):]) is not None
    )
