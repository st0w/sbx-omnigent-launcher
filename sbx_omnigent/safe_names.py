"""
Names that become a directory and a branch component.

A swarm id, run id, node id, pipeline name or repo name ends up both
as a directory under a root the launcher deletes from and as part of
a git branch name. So each is held to a small charset before it is
used for either.
"""

from __future__ import annotations

import re

import click

#: Safe charset for a swarm id and a derived repo name: the id becomes a
#: filesystem directory AND a branch component, so keep it conservative.
_SAFE_NAME_RE = re.compile(r'^[A-Za-z0-9._-]+$')


def validate_name(value: str, kind: str) -> str:
    """
    Validate a swarm id / repo name against the safe charset.

    :param value: The candidate string.
    :param kind: Human label for errors, e.g. ``"swarm id"``.
    :returns: *value* unchanged when valid.
    :raises click.ClickException: If it contains anything but letters,
        digits, ``.``, ``_``, ``-``, or is ``.``/``..``.
    """
    if (
        not isinstance(value, str)
        or value in ('.', '..')
        or not _SAFE_NAME_RE.fullmatch(value)
    ):
        raise click.ClickException(
            f'invalid {kind}: {value!r} (allowed: letters, digits, and . _ -)'
        )
    return value
