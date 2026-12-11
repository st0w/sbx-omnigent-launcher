"""
The image a run's agent VMs boot, chosen per run.

The runner writes it into the run's folder each time it starts or
resumes the run, and the launcher reads it for every session whose
worktree is one of that run's nodes. Runs of different pipelines then
boot their own images on one server, which no longer starts with a
pipeline file.

The record sits in the run folder, beside ``state.json``: outside every
VM's mount, since a VM mounts only its own ``nodes/<node>`` worktree. A
session with no record (a swarm) or a record of no image (a pipeline
with no ``image:``) boots the server's configured image. A record is
trusted only to name a local pipeline image (:data:`_LOCAL_IMAGE`),
never a registry reference, so nothing written there can make a VM
pull an image.
"""

from __future__ import annotations

import os
import re
import stat
from typing import Literal

import click
from pydantic import BaseModel, ConfigDict, StrictStr

#: The record's name in a run folder.
RECORD = 'image.json'

#: The folder a run keeps its node worktrees in.
_NODES = 'nodes'

#: A local pipeline image, as
#: :func:`sbx_omnigent.pipeline.image_spec.image_tag` names it.
_LOCAL_IMAGE = re.compile(r'localhost/omni-sbx-[a-z0-9-]+:[0-9a-f]{16}')


class RunImage(BaseModel):
    """
    The image a run's agent VMs boot.

    :param version: The record's format; bumped when its shape changes.
    :param image: The run's pipeline image, or ``None`` for the
        server's configured one.
    """

    model_config = ConfigDict(frozen=True, extra='forbid')

    version: Literal[1] = 1
    image: StrictStr | None


def render(image: str | None) -> str:
    """
    The record naming the image a run's agent VMs boot.

    :param image: The pipeline image, or ``None`` for the server's.
    :returns: The record's text, for the run folder.
    :raises ValueError: If *image* is not a local pipeline image.
    """
    if image is not None and not _LOCAL_IMAGE.fullmatch(image):
        raise ValueError(f'not a local pipeline image: {image!r}')
    return RunImage(image=image).model_dump_json()


def for_session(worktree: str, default: str) -> str:
    """
    The image a session boots, from its run's record.

    :param worktree: The session's worktree, resolved and already
        checked against the session's mount rule (see
        :mod:`sbx_omnigent.session_mounts`).
    :param default: The server's configured image.
    :returns: The run's pipeline image, or *default* when the worktree
        is not a run's node or its run records none.
    :raises click.ClickException: If the record is a link, cannot be
        read, or names anything but a local pipeline image.
    """
    parent = os.path.dirname(worktree)
    if os.path.basename(parent) != _NODES:
        return default
    path = os.path.join(os.path.dirname(parent), RECORD)
    try:
        record = _read(path)
    except FileNotFoundError:
        return default
    if record.image is None:
        return default
    if not _LOCAL_IMAGE.fullmatch(record.image):
        raise click.ClickException(
            f'{path} names {record.image!r}, which is not a local '
            f'pipeline image (localhost/omni-sbx-<name>:<fingerprint>)'
        )
    return record.image


def _read(path: str) -> RunImage:
    """
    Read a record, never through a link.

    Opened without following a link, and checked on the open file, so
    nothing can swap the record between the check and the read.

    :param path: The record.
    :returns: The record.
    :raises FileNotFoundError: If there is none.
    :raises click.ClickException: If it is a link or not a regular
        file, cannot be read, or is not a record.
    """
    try:
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
        fd = os.open(path, flags)
    except FileNotFoundError:
        raise
    except OSError as exc:
        raise click.ClickException(
            f'cannot read {path} ({exc}); the runner writes the run image '
            f'record as a regular file'
        ) from exc
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise click.ClickException(f'{path} is not a regular file')
    with os.fdopen(fd, encoding='utf-8') as fh:
        try:
            return RunImage.model_validate_json(fh.read())
        except (OSError, ValueError) as exc:
            raise click.ClickException(
                f'{path} is not a run image record this launcher can '
                f'read; resume the run so the runner writes a current one'
            ) from exc
