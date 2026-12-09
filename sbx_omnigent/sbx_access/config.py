"""
Which users the sbx service answers, and each one's run root.

The file is the host's word on who may have VMs made for them, so it
is trusted only when root owns it and its folder, and nobody else can
write either. It is read once, at start: a change takes a restart.

It also names the server's ``sbx.worktree_root``, where the server
publishes the VM budget and its egress allowlist. The service reads
both from there itself, never from a caller.

Example::

    worktree_root: /path/to/worktrees
    runners:
      - user: run-example
        project: example
        run_root: /path/to/runs/example
"""

from __future__ import annotations

import os
import posixpath
import pwd
import stat
from collections.abc import Callable, Sequence
from dataclasses import dataclass

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictStr,
    ValidationError,
    field_validator,
)


class ConfigError(Exception):
    """The service's config cannot be trusted or read."""


@dataclass(frozen=True)
class Caller:
    """
    A user the service answers.

    :param user: The user's name.
    :param uid: Its uid.
    :param project: The project its runner runs.
    :param run_root: The folder its runs live under.
    """

    user: str
    uid: int
    project: str
    run_root: str


@dataclass(frozen=True)
class Settings:
    """
    The whole config, checked.

    :param worktree_root: The server's ``sbx.worktree_root``.
    :param callers: The users answered, by uid.
    """

    worktree_root: str
    callers: dict[int, Caller]


def _plain_absolute(value: str) -> str:
    """
    :returns: *value*, an absolute folder below ``/``, written plainly.
    :raises ValueError: If it is not.
    """
    if not posixpath.isabs(value) or value == '/':
        raise ValueError('must be an absolute folder below /')
    if posixpath.normpath(value) != value:
        raise ValueError('must be written plainly, without . or ..')
    return value


class _Runner(BaseModel):
    """One entry of ``runners``."""

    model_config = ConfigDict(frozen=True, extra='forbid')

    user: StrictStr = Field(pattern=r'^[a-z_][a-z0-9_-]{0,31}$')
    #: Short enough that every VM the service makes can carry it in
    #: its name, and never ending in a dash.
    project: StrictStr = Field(
        pattern=r'^[a-z0-9](?:[a-z0-9-]{0,30}[a-z0-9])?$'
    )
    run_root: StrictStr

    @field_validator('run_root')
    @classmethod
    def _run_root(cls, value: str) -> str:
        return _plain_absolute(value)


class _Config(BaseModel):
    """The whole file."""

    model_config = ConfigDict(frozen=True, extra='forbid')

    worktree_root: StrictStr
    runners: tuple[_Runner, ...]

    @field_validator('worktree_root')
    @classmethod
    def _worktree_root(cls, value: str) -> str:
        return _plain_absolute(value)


def system_uid(user: str) -> int | None:
    """:returns: *user*'s uid, or ``None`` when there is none."""
    try:
        return pwd.getpwnam(user).pw_uid
    except KeyError:
        return None


def load(
    path: str,
    *,
    trusted_uid: int = 0,
    uid_of: Callable[[str], int | None] = system_uid,
) -> Settings:
    """
    Read the config, refusing one anybody but root could have written.

    :param path: The config file.
    :param trusted_uid: Who must own it and its folder: root, but for
        tests.
    :param uid_of: Looks a user up (injected in tests).
    :returns: The settings.
    :raises ConfigError: If the file or its folder is not root's alone,
        or it is malformed, names a user that does not exist, gives
        two callers one user, project or run root, or gives a caller a
        run root holding the worktree root.
    """
    text = _read_trusted(path, trusted_uid)
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ConfigError(f'{path} is not YAML: {exc}') from exc
    try:
        config = _Config.model_validate(raw)
    except ValidationError as exc:
        raise ConfigError(f'{path}: {_problem(exc)}') from exc
    callers = _callers(config.runners, path, uid_of)
    for caller in callers.values():
        if _within(config.worktree_root, caller.run_root):
            raise ConfigError(
                f'{path}: the run root of {caller.project!r} holds the '
                f'worktree root, where the server publishes what every '
                f'runner trusts'
            )
    return Settings(config.worktree_root, callers)


def _read_trusted(path: str, trusted_uid: int) -> str:
    """
    The file's text, when root alone could have written it.

    :param path: The config file.
    :param trusted_uid: Who must own it and its folder.
    :returns: Its text.
    :raises ConfigError: If it or its folder could be written by
        anybody else, or it is not a regular file.
    """
    folder = os.path.dirname(os.path.abspath(path))
    try:
        _require_owner(folder, os.lstat(folder), 'folder', trusted_uid)
    except OSError as exc:
        raise ConfigError(f'cannot read {folder}: {exc}') from exc
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError as exc:
        raise ConfigError(f'cannot open {path}: {exc}') from exc
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode):
        os.close(fd)
        raise ConfigError(f'{path} is not a regular file')
    with os.fdopen(fd, encoding='utf-8') as handle:
        _require_owner(path, info, 'file', trusted_uid)
        return handle.read()


def _require_owner(
    path: str, info: os.stat_result, kind: str, trusted_uid: int
) -> None:
    """
    Refuse what root does not own, or others may write.

    :param path: The path, for the message.
    :param info: Its status.
    :param kind: What it is, for the message.
    :param trusted_uid: Who must own it.
    :raises ConfigError: If so.
    """
    writable = info.st_mode & (stat.S_IWGRP | stat.S_IWOTH)
    if info.st_uid != trusted_uid or writable:
        raise ConfigError(
            f'the config {kind} {path} must be owned by root and '
            f'writable by nobody else (mode {stat.S_IMODE(info.st_mode):o},'
            f' owner uid {info.st_uid})'
        )


def _callers(
    runners: Sequence[_Runner],
    path: str,
    uid_of: Callable[[str], int | None],
) -> dict[int, Caller]:
    """
    Resolve each entry's user, refusing a clash.

    :param runners: The entries.
    :param path: The file, for messages.
    :param uid_of: Looks a user up.
    :returns: Each caller, by uid.
    :raises ConfigError: On an unknown user, root, this service's own
        user, or two entries sharing a user, project or run root, or
        one run root inside another.
    """
    out: dict[int, Caller] = {}
    for entry in runners:
        caller = _caller(entry, path, uid_of)
        for other in out.values():
            _refuse_clash(caller, other, path)
        out[caller.uid] = caller
    return out


def _caller(
    entry: _Runner, path: str, uid_of: Callable[[str], int | None]
) -> Caller:
    """
    One entry, with its user's uid.

    :param entry: The entry.
    :param path: The file, for messages.
    :param uid_of: Looks a user up.
    :returns: The caller.
    :raises ConfigError: If its user does not exist, is root, or is
        the user this service runs as.
    """
    uid = uid_of(entry.user)
    if uid is None:
        raise ConfigError(f'{path}: no user {entry.user!r}')
    if uid in (0, os.geteuid()):
        raise ConfigError(
            f'{path}: {entry.user!r} runs sbx itself, so it needs no '
            'service'
        )
    return Caller(entry.user, uid, entry.project, entry.run_root)


def _refuse_clash(new: Caller, old: Caller, path: str) -> None:
    """
    Refuse two callers who would share a user, project or run root.

    :param new: The caller being added.
    :param old: One already read.
    :param path: The file, for messages.
    :raises ConfigError: If they clash.
    """
    if new.uid == old.uid:
        raise ConfigError(f'{path}: {new.user!r} is named twice')
    if new.project == old.project:
        raise ConfigError(f'{path}: project {new.project!r} is named twice')
    for one, two in ((new, old), (old, new)):
        if two.project.startswith(one.project + '-'):
            raise ConfigError(
                f'{path}: projects {one.project!r} and {two.project!r} '
                f'would be confused in the names of their VMs'
            )
    if _within(new.run_root, old.run_root) or _within(
        old.run_root, new.run_root
    ):
        raise ConfigError(
            f'{path}: the run roots of {old.project!r} and '
            f'{new.project!r} overlap'
        )


def _within(path: str, root: str) -> bool:
    """:returns: Whether *path* is *root* or lies below it."""
    return path == root or path.startswith(root.rstrip('/') + '/')


def _problem(exc: ValidationError) -> str:
    """
    Say what is wrong with the file, one problem per entry.

    :param exc: pydantic's refusal.
    :returns: The problems, joined.
    """
    out: list[str] = []
    for error in exc.errors():
        where = ''.join(
            f'[{key}]' if isinstance(key, int) else f'.{key}'
            for key in error['loc']
        ).lstrip('.') or 'the file'
        out.append(f'{where} {_must(error["type"], error.get("ctx"))}')
    return '; '.join(out)


#: What a malformed setting must be, by pydantic's error type.
_MUST_BE = {
    'missing': 'is missing',
    'extra_forbidden': 'is not a setting',
    'string_type': 'must be a string',
    'tuple_type': 'must be a list',
    'model_type': 'must be a mapping',
    'model_attributes_type': 'must be a mapping',
    'string_pattern_mismatch': 'is not a valid name',
}


def _must(kind: str, context: dict[str, object] | None) -> str:
    """
    One problem in the launcher's words.

    :param kind: pydantic's error type.
    :param context: Its context, holding a validator's message.
    :returns: The words.
    """
    if kind == 'value_error' and context:
        return str(context.get('error'))
    return _MUST_BE.get(kind, 'is malformed')
