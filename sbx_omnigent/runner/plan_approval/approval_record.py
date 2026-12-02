"""
The record that approves a plan by its digest, and how it is read.

The approval unit writes it beside the run's status record, as the
runner's own user (see :mod:`sbx_omnigent.runner.plan_approval.digest`).
The runner reads it once and removes it, whatever it holds. It is
never followed through a link, and a record anyone but the runner's
user could have written is refused.
"""

from __future__ import annotations

import contextlib
import os
import stat
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictStr

from sbx_omnigent.runner.status import APPROVAL_SUFFIX

#: The most of an approval record that is read.
_RECORD_LIMIT = 4096


class ApprovalRecord(BaseModel):
    """
    An approval of one plan, written by the approval unit.

    :param version: The record's format.
    :param digest: ``sha256:<hex>`` of the plan approved, as the status
        record's ``candidate_digest`` gives it.
    :param phrase: ``APPROVED``, or ``APPROVED AS IS`` to accept a plan
        over the disputes its check raised.
    """

    model_config = ConfigDict(frozen=True, extra='forbid')

    version: Literal[1] = 1
    digest: StrictStr = Field(pattern=r'^sha256:[0-9a-f]{64}$')
    phrase: Literal['APPROVED', 'APPROVED AS IS'] = 'APPROVED'


class RecordRefused(Exception):
    """An approval record that cannot be trusted or read."""


def approval_path(runs: str, run_id: str) -> str:
    """
    Where a run's approval record is written.

    :param runs: The folder the run's folder is in.
    :param run_id: The run id, already validated.
    :returns: ``<runs>/<run_id>.approval.json``.
    """
    return os.path.join(runs, f'{run_id}{APPROVAL_SUFFIX}')


def take(path: str) -> ApprovalRecord | None:
    """
    Read and remove the approval record, if there is one.

    Removed whatever it holds, so a refused record is not refused again
    on every check. Never followed through a link.

    :param path: The record.
    :returns: The record, or ``None`` when there is none.
    :raises RecordRefused: When it is not a regular file this user
        owns and only this user can write, or not an approval record.
    """
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        return None
    except OSError as exc:
        _remove(path)
        raise RecordRefused(f'cannot read the approval: {exc}') from exc
    info = os.fstat(fd)
    try:
        _check_owner(info)
        with os.fdopen(fd, 'rb', closefd=False) as fh:
            raw = fh.read(_RECORD_LIMIT + 1)
    finally:
        os.close(fd)
        _remove(path, info)
    if len(raw) > _RECORD_LIMIT:
        raise RecordRefused('the approval is too large to be one')
    try:
        return ApprovalRecord.model_validate_json(raw)
    except ValueError:
        raise RecordRefused(
            'the approval is not an approval record this runner can read'
        ) from None


def _check_owner(info: os.stat_result) -> None:
    """
    Refuse a record the approval unit cannot have written.

    :param info: The open record's status.
    :raises RecordRefused: When it is not a regular file this user
        owns, or others may write it.
    """
    if not stat.S_ISREG(info.st_mode):
        raise RecordRefused('the approval is not a regular file')
    if info.st_uid != os.geteuid() or info.st_mode & 0o022:
        raise RecordRefused(
            "the approval must be owned by the runner's user and "
            'writable by no one else'
        )


def _remove(path: str, read: os.stat_result | None = None) -> None:
    """
    Remove the record, or a link in its place.

    :param path: The record.
    :param read: The record that was read, if any. Only that one is
        removed: an approval written since is left for the next check.
        Something that cannot be unlinked, such as a folder, is left
        where it is, and refused again at the next check.
    """
    with contextlib.suppress(OSError):
        now = os.lstat(path)
        if read is None or (now.st_dev, now.st_ino) == (
            read.st_dev, read.st_ino
        ):
            os.unlink(path)
