"""The ``verify:`` block: the gate run before publishing."""

from __future__ import annotations

from sbx_omnigent.pipeline.errors import PipelineError
from sbx_omnigent.pipeline.fields import (
    _opt_str,
    _parse_gate_user,
    _parse_turn_timeout,
    _require_mapping,
)
from sbx_omnigent.pipeline.model import PipelineConfig
from sbx_omnigent.verify_spec import VerifySpec


def _validate_verify_setup(config: PipelineConfig) -> None:
    """
    Refuse a gate that has no way to prepare its own sandbox.

    The gate runs in a FRESH VM with no project toolchain. The builders
    are told how to install one by the top-level ``setup:``, but that
    text is prose addressed to an agent and cannot be run as a shell —
    it used to be pasted into the gate's script, which failed on its
    first word and was reported as the branch failing its tests.

    So when a pipeline tells its agents to install a toolchain, the gate
    must be told too, in shell. ``verify.setup: ""`` states explicitly
    that the command prepares itself (a repo script that installs what
    it needs) and silences this.

    :param config: The assembled pipeline.
    :raises PipelineError: If the gate would run with no prologue while
        the agents are being told to install a toolchain.
    """
    spec = config.verify
    if spec is None or spec.setup is not None:
        return
    if not (config.setup or '').strip():
        return
    raise PipelineError(
        'this pipeline has a setup: block, so its agents are told to '
        'install a toolchain — but verify.setup is not set, and the '
        'verification gate runs in a FRESH sandbox that has none. '
        'setup: is prose for agents and is NOT shell, so it cannot be '
        'reused here. Add the install commands as shell under '
        'verify.setup:, or set verify.setup: "" if verify.command '
        'installs what it needs itself.'
    )


def _parse_verify(raw: object) -> VerifySpec | None:
    """
    Parse the optional ``verify:`` block.

    :param raw: The raw field, or ``None`` for no gate.
    :returns: The :class:`VerifySpec`, or ``None``.
    :raises PipelineError: On a malformed block, an unknown key, an
        out-of-range threshold, a bad ``user``, or a ``{coverage_min}``
        placeholder with no value to put in it (which would otherwise
        reach the shell as a literal brace and fail cryptically inside
        a microVM).
    """
    if raw is None:
        return None
    entry = _require_mapping(raw, 'verify')
    _refuse_unknown_verify_keys(entry)
    command = _opt_str(entry.get('command'), 'verify.command')
    if command is None:
        raise PipelineError('verify.command is required')
    minimum = entry.get('coverage_min')
    if minimum is not None:
        if isinstance(minimum, bool) or not isinstance(
            minimum, (int, float)
        ):
            raise PipelineError('verify.coverage_min must be a number')
        if not 0 <= minimum <= 100:
            raise PipelineError(
                'verify.coverage_min must be between 0 and 100'
            )
        minimum = float(minimum)
    demo = _opt_str(entry.get('demo'), 'verify.demo')
    setup = entry.get('setup')
    if setup is not None and not isinstance(setup, str):
        raise PipelineError('verify.setup must be a string')
    if '{coverage_min}' in (command + (demo or '')) and minimum is None:
        raise PipelineError(
            'verify.command uses {coverage_min} but verify.coverage_min '
            'is not set'
        )
    cpus = entry.get('cpus')
    if cpus is not None and (
        isinstance(cpus, bool) or not isinstance(cpus, int) or cpus < 1
    ):
        raise PipelineError('verify.cpus must be a positive integer')
    memory = entry.get('memory')
    if memory is not None and (
        not isinstance(memory, str) or not memory.strip()
    ):
        raise PipelineError(
            "verify.memory must be a non-empty string, e.g. '8g'"
        )
    timeout = _parse_turn_timeout(entry.get('timeout'))
    return VerifySpec(
        command=command,
        setup=setup,
        demo=demo,
        coverage_min=minimum,
        timeout_s=timeout if timeout is not None else 1800.0,
        image=_opt_str(entry.get('image'), 'verify.image'),
        cpus=cpus,
        memory=memory.strip() if memory else None,
        user=_parse_gate_user(entry.get('user')),
    )


#: The keys a ``verify:`` block may have.
_VERIFY_KEYS = frozenset({
    'command', 'setup', 'demo', 'coverage_min', 'timeout', 'image',
    'cpus', 'memory', 'user',
})


def _refuse_unknown_verify_keys(entry: dict[str, object]) -> None:
    """
    Refuse a ``verify:`` key this launcher does not know.

    Refused, not ignored: a misspelt ``user``, or one a launcher older
    than the key never reads, would otherwise run the gate as root
    without a word.

    :param entry: The ``verify:`` mapping.
    :raises PipelineError: Naming every unknown key.
    """
    unknown = sorted(str(key) for key in entry if key not in _VERIFY_KEYS)
    if unknown:
        raise PipelineError(
            f'verify: unknown key(s) {", ".join(repr(k) for k in unknown)}; '
            f'expected {", ".join(sorted(_VERIFY_KEYS))}'
        )
