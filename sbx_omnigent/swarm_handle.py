"""
A live swarm's handle, and its form in the swarm registry.

The registry keeps one JSON entry per swarm so the ``omni-sbx-swarm``
CLI can address a swarm across processes. An entry is read back from
disk, so the handle is a pydantic model: :func:`handle_from_entry`
names every missing or malformed key instead of failing later on one.
"""

from __future__ import annotations

from collections.abc import Sequence

import click
from pydantic import BaseModel, ConfigDict, ValidationError

#: The role name used to address the coder in the role-based API/CLI.
CODER_ROLE = 'coder'


class Reviewer(BaseModel):
    """A reviewer agent: its role label and managed session id."""

    model_config = ConfigDict(frozen=True, extra='forbid')

    role: str
    session: str


class SwarmHandle(BaseModel):
    """
    A live swarm: its worktree, the coder session, and reviewers.

    :param swarm_id: Swarm identifier (also the worktree dir + branch).
    :param repo_url: The repository the worktree was cut from.
    :param worktree_path: Absolute host path of the shared worktree.
    :param coder_session: The coder's managed session id.
    :param reviewers: The reviewer agents (role + session), each a
        :class:`Reviewer`. An entry without any has none.
    """

    model_config = ConfigDict(frozen=True, extra='forbid')

    swarm_id: str
    repo_url: str
    worktree_path: str
    coder_session: str
    reviewers: tuple[Reviewer, ...] = ()

    def session_for(self, role: str) -> str:
        """
        Resolve a role name to its managed session id.

        :param role: ``"coder"`` or a reviewer role label.
        :returns: The session id for that role.
        :raises KeyError: If no agent has that role.
        """
        if role == CODER_ROLE:
            return self.coder_session
        for reviewer in self.reviewers:
            if reviewer.role == role:
                return reviewer.session
        raise KeyError(f'no swarm agent with role {role!r}')

    def roles(self) -> list[str]:
        """:returns: All addressable role names (coder first)."""
        return [CODER_ROLE, *(r.role for r in self.reviewers)]


def handle_to_entry(
    handle: SwarmHandle,
    *,
    server: str,
    canonical_root: str,
    worktree_root: str,
) -> dict[str, object]:
    """Serialize a handle + its config into a registry entry."""
    return {
        **handle.model_dump(mode='json'),
        'server': server,
        'canonical_root': canonical_root,
        'worktree_root': worktree_root,
    }


def handle_from_entry(entry: dict[str, object]) -> SwarmHandle:
    """
    Rebuild a :class:`SwarmHandle` from a registry entry.

    :param entry: The entry. Its config keys (``server`` and the roots)
        are not part of the handle, and are left out.
    :returns: The handle.
    :raises click.ClickException: Naming every missing key or, when none
        is missing, every malformed one.
    """
    fields = {
        key: value for key, value in entry.items()
        if key in SwarmHandle.model_fields
    }
    try:
        return SwarmHandle.model_validate(fields)
    except ValidationError as exc:
        raise click.ClickException(
            f'registry entry {entry.get("swarm_id")!r}{_problem(exc)}'
        ) from exc


#: What a malformed key must be, by pydantic's error type.
_MUST_BE = {
    'string_type': 'a string',
    'tuple_type': 'a list of mappings',
    'model_type': 'a mapping',
}


def _problem(exc: ValidationError) -> str:
    """
    Say what is wrong with a registry entry.

    :param exc: pydantic's refusal of the entry.
    :returns: The rest of the sentence after the entry's name, e.g.
        `` has no repo_url, reviewers[0].role``, or
        ``: reviewers must be a list of mappings``.
    """
    errors = exc.errors()
    missing = [_key(e['loc']) for e in errors if e['type'] == 'missing']
    if missing:
        return f' has no {", ".join(missing)}'
    return ': ' + '; '.join(
        f'{_key(e["loc"])} must be {_MUST_BE.get(e["type"], "well formed")}'
        for e in errors
    )


def _key(loc: Sequence[int | str]) -> str:
    """:returns: *loc* as an entry writes it: ``reviewers[0].role``."""
    name = ''
    for key in loc:
        name += f'[{key}]' if isinstance(key, int) else f'.{key}'
    return name.lstrip('.')
