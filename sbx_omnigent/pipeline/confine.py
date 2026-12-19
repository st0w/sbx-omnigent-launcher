"""
Holding a pipeline to the folders it may read files from.

A pipeline names other files: the bases it ``extends:``, its texts
(``task_file`` and the like), its module list, and each agent's
``prompt_file`` and ``skills``. A pipeline read from a repository is
held to its own folder there, so the reviewed folder is everything
that decides what a run does: a file it names outside that folder,
such as a brief in a checkout the agents can change, is refused. The
caller adds the folder of the bases the launcher ships, which may be
extended.

Every path is resolved first, so a link that leads outside counts as
where it leads.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from pathlib import Path

from sbx_omnigent.pipeline.document import PipelineFile
from sbx_omnigent.pipeline.errors import PipelineError

#: The top-level keys that name a file, relative to the pipeline file.
FILE_KEYS = (
    'task_file', 'acceptance_file', 'context_file', 'setup_file',
    'subtask_file',
)

#: The keys of an ``agents:`` entry that name a file or folder.
AGENT_FILE_KEYS = ('prompt_file', 'skills')


def confine(
    doc: PipelineFile,
    sources: Sequence[Path],
    base_dir: Path,
    within: Sequence[Path],
) -> None:
    """
    Refuse a pipeline that names a file outside *within*.

    :param doc: The validated document.
    :param sources: The pipeline files it came from: the project file
        and each base it extends.
    :param base_dir: The folder its relative paths resolve against.
    :param within: The folders it may read from.
    :raises PipelineError: Naming the first path outside them.
    """
    roots = [root.resolve() for root in within]
    for key, path in _named(doc, sources, base_dir):
        found = path.resolve()
        if not any(found.is_relative_to(root) for root in roots):
            raise PipelineError(
                f'{key} names {found}, outside the folders this pipeline '
                f'may read from ({", ".join(str(r) for r in roots)}): '
                f'keep every file it uses beside it'
            )


def _named(
    doc: PipelineFile, sources: Sequence[Path], base_dir: Path
) -> Iterator[tuple[str, Path]]:
    """
    Every path the pipeline reads, with the key that names it.

    :param doc: The validated document.
    :param sources: The pipeline files it came from.
    :param base_dir: The folder relative paths resolve against.
    :returns: ``(key, path)`` pairs, the pipeline files first.
    """
    for source in sources:
        yield 'the pipeline', source
    for key in FILE_KEYS:
        value = getattr(doc, key)
        if value is not None:
            yield key, base_dir / value
    for name, agent in doc.agents.items():
        for key in AGENT_FILE_KEYS:
            value = getattr(agent, key)
            if value is not None:
                yield f'agent {name!r} {key}', base_dir / value
