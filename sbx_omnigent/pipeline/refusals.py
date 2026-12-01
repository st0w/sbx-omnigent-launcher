"""
Turning pydantic's validation errors into the launcher's own wording.

pydantic reports where a value went wrong as a path of keys and list
positions (``('stages', 2, 'parallel', 0, 'from')``). An operator thinks
in the names the launcher has always used, so each path is read back
against the file to name it that way: ``stage 'build' from``,
``agent 'coder' model``, ``verify.cpus``, ``egress[0]``.
"""

from __future__ import annotations

from collections.abc import Sequence

from pydantic import ValidationError
from pydantic_core import ErrorDetails

from sbx_omnigent.pipeline.errors import PipelineError
from sbx_omnigent.pipeline.schema import BLOCK, FIELD, MISSING, WHOLE

#: The keys whose entries are named by their own id, not their path.
_STAGE_LISTS = frozenset({'stages', 'parallel'})


def refusal(exc: ValidationError, raw: object) -> PipelineError:
    """
    The :class:`PipelineError` an operator reads for a refused file.

    Every problem pydantic found is named, one per line, so a file with
    three mistakes is fixed in one pass rather than three.

    :param exc: The error from validating *raw*.
    :param raw: The file as parsed, to name stages by their ids.
    :returns: The error, to raise.
    """
    lines: list[str] = []
    for error in exc.errors():
        line = _sentence(error, raw)
        if line not in lines:
            lines.append(line)
    return PipelineError('\n'.join(lines))


def _sentence(error: ErrorDetails, raw: object) -> str:
    """
    Word one pydantic error the launcher's way.

    :param error: One entry of :meth:`ValidationError.errors`.
    :param raw: The file as parsed.
    :returns: The sentence.
    """
    loc = tuple(error['loc'])
    context = error.get('ctx') or {}
    kind = error['type']
    if kind == WHOLE:
        return str(context['message'])
    if kind == FIELD:
        return f'{label(loc, raw)} {context["message"]}'
    if kind == BLOCK:
        return f'{label(loc, raw)}: {context["message"]}'
    if kind == MISSING:
        name = label((*loc, context['key']), raw)
        why = context.get('why')
        return f'{name} is required: {why}' if why else f'{name} is required'
    # A type of error the field types do not raise. Named all the same,
    # so the operator still learns which key; the tests hold every
    # field to the launcher's wording, so this is not reached today.
    return f'{label(loc, raw)}: {error["msg"]}'


def label(loc: Sequence[int | str], raw: object) -> str:
    """
    Name the key at *loc* the way the launcher's messages always have.

    :param loc: pydantic's path to the value.
    :param raw: The file as parsed.
    :returns: e.g. ``stage 'build' from``, ``verify.cpus``,
        ``egress[0]``, or ``pipeline`` for the file itself.
    """
    name = ''
    node = raw
    steps = list(loc)
    while steps:
        key = steps.pop(0)
        after = steps[0] if steps else None
        if key in _STAGE_LISTS and isinstance(after, int):
            steps.pop(0)
            node = _child(_child(node, key), after)
            name = _stage_name(node, after)
        elif key == 'agents' and steps and not name:
            agent = steps.pop(0)
            node = _child(_child(node, key), agent)
            name = f'agent {agent!r}'
        elif isinstance(key, int):
            node = _child(node, key)
            name = f'{name}[{key}]'
        else:
            node = _child(node, key)
            name = _join(name, key)
    return name or 'pipeline'


def _join(name: str, key: str) -> str:
    """
    Append *key* to *name*: after a space for a stage or an agent.

    :param name: What is named so far; empty at the top level.
    :param key: The next key.
    :returns: ``stage 'x' from``, ``verify.cpus``, or ``repo``.
    """
    if not name:
        return key
    if name.startswith(('stage ', 'agent ')) and not name.endswith(']'):
        return f'{name} {key}'
    return f'{name}.{key}'


def _stage_name(stage: object, index: int) -> str:
    """
    Name a stage by its id, or by its position when it has none.

    :param stage: The stage as parsed.
    :param index: Its position in its list.
    :returns: ``stage 'build'`` or ``stage #2``.
    """
    sid = stage.get('id') if isinstance(stage, dict) else None
    if isinstance(sid, str) and sid.strip():
        return f'stage {sid.strip()!r}'
    return f'stage #{index}'


def _child(node: object, key: int | str) -> object:
    """:returns: *node*'s entry at *key*, or ``None``."""
    if isinstance(node, dict):
        return node.get(key)
    if isinstance(node, list) and isinstance(key, int) and key < len(node):
        return node[key]
    return None
