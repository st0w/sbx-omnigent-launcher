"""Parsers for the single values and small blocks of a config."""

from __future__ import annotations

import re
from pathlib import Path, PurePosixPath

from sbx_omnigent.pipeline.errors import PipelineError
from sbx_omnigent.pipeline.model import DiskSpec


def _require_mapping(value: object, what: str) -> dict[str, object]:
    """Return *value* as a dict or raise a :class:`PipelineError`."""
    if not isinstance(value, dict):
        raise PipelineError(f'{what} must be a mapping')
    return value


def _opt_str(value: object, what: str) -> str | None:
    """Coerce an optional YAML scalar to a non-empty string or None."""
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise PipelineError(f'{what} must be a non-empty string')
    return value.strip()


def _str_tuple(value: object) -> tuple[str, ...] | None:
    """
    Coerce a name or list-of-names into a tuple of strings.

    :param value: A string, a list of strings, or ``None``.
    :returns: The tuple (empty for ``None``/``[]``), or ``None`` when
        *value* is neither a string nor an all-string list.
    """
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,)
    if isinstance(value, list) and all(isinstance(x, str) for x in value):
        return tuple(value)
    return None


def _parse_plan_artifact(value: object) -> str | None:
    """
    Validate the optional ``plan_artifact`` path.

    :param value: The raw ``plan_artifact`` field, or ``None``.
    :returns: A safe repo-relative path, or ``None`` for the default.
    :raises PipelineError: If it is not a relative, non-escaping path.
    """
    path = _opt_str(value, 'plan_artifact')
    if path is None:
        return None
    norm = PurePosixPath(path)
    if norm.is_absolute() or '..' in norm.parts:
        raise PipelineError(
            f'plan_artifact must be a relative path inside the repo: '
            f'{path!r}'
        )
    return path


def _refuse_build_cache(root: dict[str, object]) -> None:
    """
    Refuse the retired ``build_cache`` key, whatever its value (#144).

    It carried build output between nodes through the host mount. Live,
    builds there ran many times slower than on a VM's own disk and read
    back truncated objects, so every stage now builds on its VM's own
    disk and nothing uses a cache. Refused rather than ignored, so a
    file that sets it doesn't read as if it still did something.

    :param root: The pipeline's top-level mapping.
    :raises PipelineError: If ``build_cache`` is present.
    """
    if 'build_cache' in root:
        raise PipelineError(
            'build_cache is no longer supported: every stage builds on '
            "its VM's own disk, where builds are many times faster than "
            'through the host mount, so nothing uses a cache. Delete the '
            'line.'
        )


def _parse_prewarm(value: object) -> bool:
    """
    Validate the optional ``prewarm`` switch.

    :param value: The raw field, or ``None`` when unset.
    :returns: ``True`` when unset.
    :raises PipelineError: If it is anything but a boolean.
    """
    if value is None:
        return True
    if not isinstance(value, bool):
        raise PipelineError(f'prewarm must be true or false, not {value!r}')
    return value


#: One declared host: a DNS name or IPv4 address, with an optional
#: port. Deliberately narrower than what ``sbx`` accepts as a rule.
_EGRESS_HOST_RE = re.compile(
    r'(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)*'
    r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?'
    r'(?::([1-9][0-9]{0,4}))?'
)


def _parse_egress(value: object) -> tuple[str, ...]:
    """
    Validate the optional ``egress`` list of declared hosts.

    Each entry is a host the pipeline will fetch from, checked before
    any turn against what its VMs may reach (#41). So it is a concrete
    target, not an allow rule: patterns, URLs and comma lists are
    refused, and so is IPv6, which ``sbx`` needs in bracket form.

    :param value: The raw field, or ``None`` when unset.
    :returns: The hosts, or ``()`` when unset.
    :raises PipelineError: If it is not a list of ``host`` or
        ``host:port`` strings.
    """
    if value is None:
        return ()
    if not isinstance(value, list):
        raise PipelineError(
            "egress must be a list of hosts, e.g. ['sh.rustup.rs']"
        )
    out = []
    for i, entry in enumerate(value):
        match = (
            _EGRESS_HOST_RE.fullmatch(entry)
            if isinstance(entry, str) else None
        )
        if match is None or int(match.group(1) or '1') > 65535:
            raise PipelineError(
                f'egress[{i}] must be a host or host:port, e.g. '
                f"'sh.rustup.rs' or 'deb.debian.org:80', not {entry!r}"
            )
        out.append(entry)
    return tuple(out)


def _parse_globs(value: object, what: str) -> tuple[str, ...]:
    """
    Validate an optional list of glob patterns.

    :param value: The raw field, or ``None`` when unset.
    :param what: Field name, for error messages.
    :returns: The patterns, or ``()`` when unset.
    :raises PipelineError: If it is not a list of non-empty strings.
    """
    if value is None:
        return ()
    if not isinstance(value, list):
        raise PipelineError(f'{what} must be a list of glob patterns')
    out = []
    for i, entry in enumerate(value):
        pattern = _opt_str(entry, f'{what}[{i}]')
        if pattern is None:
            raise PipelineError(f'{what}[{i}] must be a non-empty string')
        out.append(pattern)
    return tuple(out)


def _parse_generated(value: object) -> tuple[str, ...]:
    """
    Validate the optional ``generated:`` glob list.

    :param value: The raw field, or ``None`` for the runner default.
    :returns: The patterns, or ``()`` when unset.
    :raises PipelineError: If it is not a list of non-empty strings.
    """
    if value is None:
        return ()
    if not isinstance(value, list):
        raise PipelineError('generated must be a list of glob patterns')
    out = []
    for i, entry in enumerate(value):
        pattern = _opt_str(entry, f'generated[{i}]')
        if pattern is None:
            raise PipelineError(f'generated[{i}] must be a non-empty string')
        out.append(pattern)
    return tuple(out)


def _parse_disk(raw: object) -> DiskSpec:
    """
    Parse the optional ``disk:`` block.

    :param raw: The raw field, or ``None`` for the defaults.
    :returns: The :class:`DiskSpec`.
    :raises PipelineError: If a value is not a non-negative number. Zero
        is allowed — deliberately zeroing a term is a legitimate way to
        say "this project does not pay that cost".
    """
    if raw is None:
        return DiskSpec()
    entry = _require_mapping(raw, 'disk')
    values: dict[str, float] = {}
    for key in ('per_vm_gb', 'per_worktree_gb', 'headroom_gb'):
        value = entry.get(key)
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise PipelineError(f'disk.{key} must be a number')
        if value < 0:
            raise PipelineError(f'disk.{key} must not be negative')
        values[key] = float(value)
    return DiskSpec(**values)


#: A plain username: what ``useradd`` accepts by default, and nothing
#: ``sbx exec -u`` would read as a uid or a ``user:group`` pair.
_GATE_USER_RE = re.compile(r'[a-z_][a-z0-9_-]{0,31}')


def _parse_gate_user(value: object) -> str | None:
    """
    Validate ``verify.user``, the user the gate's steps run as.

    :param value: The raw field, or ``None`` for the image's default.
    :returns: The username, or ``None``.
    :raises PipelineError: If it is root, uid 0, or not a plain
        username.
    """
    if value is None:
        return None
    if value in ('root', '0') or (type(value) is int and value == 0):
        raise PipelineError(
            'verify.user must not be root: leave it unset to run the gate '
            'as root, or name the ordinary user the image creates'
        )
    if not isinstance(value, str) or not _GATE_USER_RE.fullmatch(value):
        raise PipelineError(
            'verify.user must be a plain username: lowercase letters, '
            'digits, _ and -, starting with a letter or _, at most 32 '
            'characters; no uid and no group'
        )
    return value


def _parse_turn_timeout(value: object) -> float | None:
    """
    Validate the optional ``turn_timeout`` (seconds).

    :param value: The raw field, or ``None`` for the runner default.
    :returns: A positive number of seconds, or ``None``.
    :raises PipelineError: If it is not a positive number.
    """
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PipelineError('turn_timeout must be a positive number')
    if value <= 0:
        raise PipelineError('turn_timeout must be a positive number')
    return float(value)


def _resolve_text_or_file(
    root: dict[str, object], base_dir: Path, key: str
) -> str | None:
    """
    Resolve a top-level text field as inline or from a ``<key>_file``.

    Mirrors an agent's ``prompt`` / ``prompt_file`` pair for the
    pipeline-wide text fields (``task``, ``acceptance``, ``context``):
    ``<key>:`` is inline text and ``<key>_file:`` reads it from a path
    relative to the pipeline file (handy for a long brief kept in its
    own file). At most one of the pair may be set.

    :param root: The parsed pipeline mapping.
    :param base_dir: Directory the pipeline file lives in (resolves the
        ``<key>_file`` relative path).
    :param key: The field name, e.g. ``'task'``.
    :returns: The text, or ``None`` when neither is set.
    :raises PipelineError: If both are set, or the file cannot be read.
    """
    inline = _opt_str(root.get(key), key)
    file_key = f'{key}_file'
    path = _opt_str(root.get(file_key), file_key)
    if path is None:
        return inline
    if inline is not None:
        raise PipelineError(f'set only one of {key} / {file_key}')
    fpath = (base_dir / path).resolve()
    try:
        return fpath.read_text(encoding='utf-8')
    except OSError as exc:
        raise PipelineError(
            f'cannot read {file_key} {path!r}'
        ) from exc
