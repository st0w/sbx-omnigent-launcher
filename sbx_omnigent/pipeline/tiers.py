"""
Which settings a base may hold, and which a project file may.

When a project file ``extends:`` a base, the two hold different things.
The base, kept in a config repo several projects share, holds the
pipeline's shape: its agents, stages, timeouts and image. The project
file, kept in the project's own repo, holds what is the project's own:
its repo, brief, toolchain, gate and hosts. Logins, tokens, the server
URL and the VM budget live on the host only, and no pipeline setting
can hold one.

Each file is checked against its tier before the merge. The lists are
fixed: a setting the pipeline file takes but no list names is refused
in both tiers, so a new setting is allowed only when it is placed here
on purpose. A key the pipeline file does not take at all is left to
the schema, which refuses it with the keys it does take.

A file that extends nothing is a whole pipeline on its own and may hold
every setting.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from sbx_omnigent.pipeline.document import PipelineFile
from sbx_omnigent.pipeline.errors import PipelineError
from sbx_omnigent.pipeline.image_spec import ImageSpec
from sbx_omnigent.pipeline.model import PublishSpec
from sbx_omnigent.pipeline.schema import file_keys

#: Every top-level key a pipeline file may write.
KNOWN = frozenset(file_keys(PipelineFile)) | {'extends'}

#: The blocks split between the tiers, and every key each may write.
SPLIT = {
    'image': frozenset(file_keys(ImageSpec)),
    'publish': frozenset(file_keys(PublishSpec)),
}


@dataclass(frozen=True)
class Tier:
    """
    The settings one kind of file may hold.

    :param keys: Top-level keys it may set whole.
    :param blocks: For each split block, the keys of it it may set.
    :param refusal: The message for keys it may not set, with
        ``{file}``, ``{keys}`` and ``{them}`` (``it`` or ``them``) to
        fill in.
    """

    keys: frozenset[str]
    blocks: Mapping[str, frozenset[str]]
    refusal: str


#: What a base holds: the pipeline's shape, shared by every project.
BASE = Tier(
    keys=frozenset({
        'version', 'extends', 'agents', 'stages', 'prewarm',
        'turn_timeout',
    }),
    blocks={
        'image': frozenset({
            'from', 'claude_plugins', 'cpus', 'memory', 'timeout',
        }),
        'publish': frozenset({'branch'}),
    },
    refusal=(
        '{file}: a base cannot set {keys}. Each project sets {them} in '
        'its own file, which extends this base.'
    ),
)

#: What a project file that extends a base holds: the project's own.
PROJECT = Tier(
    keys=frozenset({
        'version', 'extends', 'name', 'repo', 'base_branch', 'task',
        'task_file', 'acceptance', 'acceptance_file', 'subtasks',
        'subtask_file', 'context', 'context_file', 'setup', 'setup_file',
        'plan_artifact', 'generated', 'guarded', 'test_paths', 'egress',
        'verify', 'disk',
    }),
    blocks={
        'image': frozenset({'setup'}),
        'publish': frozenset({'mode'}),
    },
    refusal=(
        '{file}: a project file that extends a base cannot set {keys}. '
        'Every project shares {them}: set {them} in the base.'
    ),
)


def check(
    doc: Mapping[object, object], tier: Tier, shown: str | Path
) -> None:
    """
    Refuse the settings in *doc* that its tier may not hold.

    Every such setting is named at once, so one edit fixes the file.

    :param doc: One file's document, before the merge, with the
        ``publish:`` shorthand already written out as a mapping.
    :param tier: The tier the file is in.
    :param shown: The file, as a message names it.
    :raises PipelineError: Naming the file and the settings.
    """
    found = misplaced(doc, tier)
    if found:
        raise PipelineError(
            tier.refusal.format(
                file=shown,
                keys=', '.join(found),
                them='it' if len(found) == 1 else 'them',
            )
        )


def misplaced(doc: Mapping[object, object], tier: Tier) -> list[str]:
    """
    The settings in *doc* that *tier* may not hold.

    A key set to null is still named: the file says it, and it is not
    the file's to say. A key the pipeline file does not take at all,
    and a split block that is not a mapping, are left for the schema
    to refuse.

    :param doc: One file's document.
    :param tier: The tier the file is in.
    :returns: Each setting, as ``key`` or ``block.key``, in file order.
    """
    found: list[str] = []
    for key, value in doc.items():
        if not isinstance(key, str) or key in tier.keys or key not in KNOWN:
            continue
        if key not in SPLIT:
            found.append(key)
        elif isinstance(value, dict):
            found.extend(
                f'{key}.{sub}' for sub in value
                if sub in SPLIT[key] and sub not in tier.blocks[key]
            )
    return found
