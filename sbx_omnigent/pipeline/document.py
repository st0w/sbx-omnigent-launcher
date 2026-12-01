"""
A ``pipeline.yaml`` as written, before anything it names is read.

:class:`PipelineFile` declares every key a pipeline file may have and
what each must hold. Reading the files it names (``task_file``, an
agent's ``prompt_file``), filling in templates and cleaning names is
:func:`sbx_omnigent.pipeline.load.load_pipeline`'s job, which turns
this into a :class:`sbx_omnigent.pipeline.model.PipelineConfig`.
"""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import Annotated

from pydantic import (
    AfterValidator,
    BeforeValidator,
    Field,
    model_validator,
)

from sbx_omnigent.pipeline.image_spec import ImageSpec
from sbx_omnigent.pipeline.model import (
    DiskSpec,
    PublishSpec,
    StageList,
    Subtask,
)
from sbx_omnigent.pipeline.schema import (
    FileModel,
    Flag,
    Globs,
    Hosts,
    PositiveNumber,
    Text,
    field_error,
    list_of,
    whole_error,
)
from sbx_omnigent.verify_spec import VerifySpec


class AgentEntry(FileModel):
    """
    One ``agents:`` entry as written.

    :param template: A shipped role template supplying the prompt.
    :param prompt: The prompt, inline.
    :param prompt_file: A file holding the prompt, relative to the
        pipeline file. At most one of ``prompt`` and ``prompt_file``.
    :param harness: The Omnigent harness; ``claude-native`` when unset.
    :param model: A model to pin at session create.
    :param effort: A reasoning effort to pin at session create.
    :param skills: A skills directory, relative to the pipeline file.
    """

    template: Text | None = None
    prompt: Text | None = None
    prompt_file: Text | None = None
    harness: Text | None = None
    model: Text | None = None
    effort: Text | None = None
    skills: Text | None = None


def _agents(value: object) -> object:
    """:returns: *value*, when it maps agent names to their entries."""
    if not isinstance(value, dict) or not all(
        isinstance(name, str) for name in value
    ):
        raise field_error('must be a mapping of agent names to agents')
    if not value:
        raise field_error('must declare at least one agent')
    return value


def _version(value: object) -> int:
    """:returns: *value*, when it is the one file format there is."""
    if type(value) is not int or value != 1:
        raise field_error(f'must be 1, not {value!r}')
    return value


def _repo_path(path: str) -> str:
    """:returns: *path*, when it is relative and inside the repo."""
    norm = PurePosixPath(path)
    if norm.is_absolute() or '..' in norm.parts:
        raise field_error(f'must be a relative path inside the repo: {path!r}')
    return path


def _subtask_list(value: object) -> list[object]:
    """:returns: The entries of a non-empty ``subtasks:`` list."""
    entries = list_of(value, 'must be a non-empty list')
    if not entries:
        raise field_error('must be a non-empty list')
    return entries


#: The keys a file may set inline or name a file for, but not both.
_TEXT_PAIRS = ('task', 'acceptance', 'context', 'setup', 'subtasks')


class PipelineFile(FileModel):
    """
    Every key a ``pipeline.yaml`` may have, and what each must hold.

    What each key means is documented on
    :class:`sbx_omnigent.pipeline.model.PipelineConfig`. The ``*_file``
    keys name a file, relative to the pipeline file, holding the text
    of the key they are named for.
    """

    version: Annotated[int, BeforeValidator(_version)] | None = None
    name: Text | None = None
    repo: Text
    base_branch: Text | None = None
    agents: Annotated[
        dict[str, AgentEntry], BeforeValidator(_agents)
    ] = Field(description='the agents the stages run, by name')
    stages: StageList | None = None
    publish: PublishSpec = PublishSpec()
    task: Text | None = None
    task_file: Text | None = None
    acceptance: Text | None = None
    acceptance_file: Text | None = None
    plan_artifact: Annotated[Text, AfterValidator(_repo_path)] | None = None
    context: Text | None = None
    context_file: Text | None = None
    setup: Text | None = None
    setup_file: Text | None = None
    generated: Globs = ()
    guarded: Globs = ()
    test_paths: Globs = ()
    prewarm: Flag = True
    egress: Hosts = ()
    subtasks: Annotated[
        tuple[Subtask, ...], BeforeValidator(_subtask_list)
    ] | None = None
    subtask_file: Text | None = None
    turn_timeout: PositiveNumber | None = None
    verify: VerifySpec | None = None
    image: ImageSpec | None = None
    disk: DiskSpec = DiskSpec()

    @model_validator(mode='before')
    @classmethod
    def _refuse_build_cache(cls, data: object) -> object:
        """
        Refuse the retired ``build_cache`` key, whatever it is (#144).

        It carried build output between nodes through the host mount.
        Live, builds there ran many times slower than on a VM's own
        disk and read back truncated objects, so every stage now builds
        on its VM's own disk and nothing uses a cache. Refused with its
        own message, so a file that sets it learns why.

        :param data: The file's top-level mapping.
        :returns: *data*, unchanged.
        :raises PydanticCustomError: If ``build_cache`` is present.
        """
        if isinstance(data, dict) and 'build_cache' in data:
            raise whole_error(
                'build_cache is no longer supported: every stage builds on '
                "its VM's own disk, where builds are many times faster "
                'than through the host mount, so nothing uses a cache. '
                'Delete the line.'
            )
        return data

    @model_validator(mode='after')
    def _one_of_each_pair(self) -> PipelineFile:
        """
        Refuse a key set both inline and from a file.

        :returns: The file.
        :raises PydanticCustomError: Naming the pair.
        """
        for key in _TEXT_PAIRS:
            file_key = 'subtask_file' if key == 'subtasks' else f'{key}_file'
            if (
                getattr(self, key) is not None
                and getattr(self, file_key) is not None
            ):
                raise whole_error(f'set only one of {key} / {file_key}')
        return self
