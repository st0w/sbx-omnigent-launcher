"""A plan's versions, as the record committed beside the plan.

Each version the human accepted in planning is listed with how it came
to be, its size and its digest, followed by the diff from the version
before it. The plan committed beside this record is the last version,
so every earlier one can be rebuilt by undoing the diffs in turn, and
checked against its digest; no version is copied out whole.
"""

from __future__ import annotations

import itertools
import re
from pathlib import PurePosixPath

from sbx_omnigent.runner.plan_approval.versions import PlanVersion, plan_diff
from sbx_omnigent.runner.status import plan_digest

#: How each kind of version came to be, as the record says it.
_HOW = {
    'approved': 'approved as written',
    'rewritten': 'rewritten by the planner, then approved',
    'edited': 'approved edits, applied exactly',
}


def render_plan_history(
    versions: tuple[PlanVersion, ...], *, title: str, plan_doc: str
) -> str:
    """
    Render a plan's versions as a committable record.

    :param versions: The versions, oldest first.
    :param title: Heading for the document.
    :param plan_doc: The plan's own repo path, which is the last
        version.
    :returns: The markdown document, or ``''`` for no versions.
    """
    if not versions:
        return ''
    plan_name = PurePosixPath(plan_doc).name
    parts = [
        f'# {title}',
        '',
        f'Every version of the plan accepted in planning, oldest first. '
        f'The last is the plan itself, [{plan_name}]({plan_name}). Each '
        f'diff below turns one version into the next, so an earlier '
        f'version is the plan with the diffs after it undone; its digest '
        f'confirms it.',
        '',
        '| Version | How | Characters | SHA-256 |',
        '| --- | --- | --- | --- |',
    ]
    for version in versions:
        digest = (plan_digest(version.text) or '').removeprefix('sha256:')
        parts.append(
            f'| {version.number} | {_HOW.get(version.source, version.source)}'
            f' | {len(version.text):,} | `{digest}` |'
        )
    for old, new in itertools.pairwise(versions):
        diff = plan_diff(old, new)
        fence = _fence(diff)
        parts += [
            '',
            f'## Version {old.number} to {new.number}',
            '',
            f'{fence}diff',
            diff,
            fence,
        ]
    return '\n'.join(parts) + '\n'


def _fence(text: str) -> str:
    """
    A code fence longer than any run of backticks in *text*.

    A plan holds code blocks of its own, and a diff of one would close
    a plain three-backtick fence early.

    :param text: What goes inside the fence.
    :returns: The fence.
    """
    longest = max((len(run) for run in re.findall('`+', text)), default=0)
    return '`' * max(3, longest + 1)
