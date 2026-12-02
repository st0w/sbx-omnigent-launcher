"""
The pipeline agents the server registered, for the runner to check.

The server registers a pipeline's agents once, at startup, from the
pipeline file as it was then. A prompt, context, template or skills
edit made after that reaches no run until the server restarts, and
before this record a run used the old prompt with nothing to say so.
The server publishes a fingerprint of each bundle it registered into
``sbx.worktree_root``, and the runner refuses to start when the
pipeline file's bundles no longer match it.
"""

from __future__ import annotations

import json
import os
import tempfile
from typing import Literal

from pydantic import BaseModel, ConfigDict, StrictStr, ValidationError

#: Where the server publishes the record, in its ``sbx.worktree_root``.
AGENTS_FILE = '.sbx-omnigent-agents.json'

#: What to tell an operator whenever the record cannot be trusted.
_RESTART = (
    'Restart the server (omni-sbx server --pipeline <this pipeline '
    'file>): it registers the agents only when it starts.'
)


class RegistrationError(Exception):
    """The server's record of its agents is missing or unreadable."""


class RegisteredAgents(BaseModel):
    """
    The bundles the server registered at its last start.

    :param version: The record's format; bumped when its shape changes.
    :param pipeline: The name of the pipeline whose agents these are.
    :param agents: Each agent's bundle fingerprint, by agent name (see
        :func:`sbx_omnigent.pipeline.bundles.bundle_digests`).
    """

    model_config = ConfigDict(frozen=True, extra='forbid')

    version: Literal[1] = 1
    pipeline: StrictStr
    agents: dict[StrictStr, StrictStr]


def publish(worktree_root: str, record: RegisteredAgents) -> None:
    """
    Write the record for runners to read.

    Written to a temporary file and renamed into place, so a runner
    never reads it half-written. Readable by the owner only.

    :param worktree_root: The server's ``sbx.worktree_root``; created
        if it does not exist yet.
    :param record: What the server registered.
    :raises OSError: If the file cannot be written.
    """
    os.makedirs(worktree_root, exist_ok=True)
    fd, staged = tempfile.mkstemp(dir=worktree_root, prefix=f'{AGENTS_FILE}.')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as fh:
            fh.write(record.model_dump_json())
        os.replace(staged, os.path.join(worktree_root, AGENTS_FILE))
    except BaseException:
        if os.path.exists(staged):
            os.unlink(staged)
        raise


def read(worktree_root: str) -> RegisteredAgents:
    """
    Read the record the server published.

    :param worktree_root: The runner's ``--worktree-root``.
    :returns: The record.
    :raises RegistrationError: If it is missing or malformed.
    """
    path = os.path.join(worktree_root, AGENTS_FILE)
    try:
        with open(path, encoding='utf-8') as fh:
            raw = json.load(fh)
    except FileNotFoundError:
        raise RegistrationError(
            f'the server has not recorded the pipeline agents it '
            f'registered ({path}), so this run cannot tell whether they '
            f'are current. {_RESTART} Check too that '
            f"'sandbox.sbx.worktree_root' in its config is the same "
            f'directory as --worktree-root.'
        ) from None
    except (OSError, ValueError) as exc:
        raise RegistrationError(f'cannot read {path}: {exc}') from exc
    try:
        return RegisteredAgents.model_validate(raw)
    except ValidationError:
        raise RegistrationError(
            f'{path} is not a record of registered agents this runner '
            f'can read. {_RESTART}'
        ) from None
