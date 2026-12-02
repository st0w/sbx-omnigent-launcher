"""
Omnigent's own rules for an agent's model and effort.

Loaded only when a check needs one. Omnigent is not published, so the
places that check pipeline files without it (a project repo's
pre-commit hook and CI) cannot install it. A project file holds no
agents and never needs these rules. A file whose agents do need them,
checked where Omnigent is missing, is refused rather than passed with
the check skipped.
"""

from __future__ import annotations

import importlib
from types import ModuleType

from sbx_omnigent.pipeline.errors import PipelineError

#: The launcher module that imports these rules from Omnigent.
_COMPAT = 'sbx_omnigent._compat'


def model_family_mismatch(
    agent_name: str, harness: str, model: str
) -> str | None:
    """
    Why *harness* cannot run *model*, by Omnigent's own dispatch rule.

    :param agent_name: The agent, for the refusal.
    :param harness: The agent's harness.
    :param model: The model it pins.
    :returns: The reason, or ``None`` when the harness can run it.
    :raises PipelineError: If Omnigent is not installed here.
    """
    rule = _compat(agent_name, f'model {model!r}').model_family_mismatch
    if not callable(rule):
        raise TypeError(f'{_COMPAT}.model_family_mismatch is not callable')
    reason = rule(harness, model)
    if reason is not None and not isinstance(reason, str):
        raise TypeError(f'{_COMPAT}.model_family_mismatch returned {reason!r}')
    return reason


def codex_efforts(agent_name: str, effort: str) -> frozenset[str]:
    """
    The efforts the launcher passes to Codex, from Omnigent's ladder.

    :param agent_name: The agent, for the refusal.
    :param effort: The effort it sets.
    :returns: Every effort Codex is launched with.
    :raises PipelineError: If Omnigent is not installed here.
    """
    efforts = _compat(agent_name, f'effort {effort!r}').CODEX_EFFORTS
    if not isinstance(efforts, frozenset | set | tuple | list) or not all(
        isinstance(each, str) for each in efforts
    ):
        raise TypeError(f'{_COMPAT}.CODEX_EFFORTS is not a set of names')
    return frozenset(efforts)


def _compat(agent_name: str, setting: str) -> ModuleType:
    """
    The launcher's Omnigent imports, loaded on first use.

    :param agent_name: The agent being checked.
    :param setting: What of it needs Omnigent, e.g. ``"model 'x'"``.
    :returns: :mod:`sbx_omnigent._compat`.
    :raises PipelineError: If Omnigent is not installed here.
    """
    try:
        return importlib.import_module(_COMPAT)
    except ImportError as exc:
        raise PipelineError(
            f'agent {agent_name!r}: checking its {setting} needs '
            f'Omnigent, which is not installed here ({exc}). Check this '
            f"file where Omnigent is installed, such as the server's "
            f'environment. A project file holds no agents and can be '
            f'checked anywhere with --tier project.'
        ) from exc
