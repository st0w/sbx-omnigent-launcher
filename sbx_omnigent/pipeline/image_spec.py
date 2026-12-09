"""The ``image:`` block, and the tag of the image it builds."""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING, Annotated

from pydantic import AfterValidator, BeforeValidator, Field

from sbx_omnigent import claude_plugins
from sbx_omnigent.pipeline.errors import PipelineError
from sbx_omnigent.pipeline.schema import (
    FileModel,
    PositiveInt,
    PositiveNumber,
    Text,
    block_error,
    field_error,
    list_of,
)

if TYPE_CHECKING:
    # Only named in annotations: model.py imports ImageSpec from here.
    from sbx_omnigent.pipeline.model import PipelineConfig

#: Bumped when what goes into an image changes for a reason other than
#: its recipe, so every pipeline's image is rebuilt once.
_IMAGE_FORMAT = 'omni-sbx-image-v1'


def _plugin_id(value: object) -> str:
    """:returns: *value*, when it names a Claude Code plugin."""
    try:
        return claude_plugins.validate_plugin_id(value)
    except ValueError as exc:
        raise block_error(str(exc)) from exc


def _plugin_list(value: object) -> list[object]:
    """:returns: The entries of ``image.claude_plugins``."""
    return list_of(
        value, 'must be a list, like [claude-security@claude-plugins-official]'
    )


def _distinct(plugins: tuple[str, ...]) -> tuple[str, ...]:
    """:returns: *plugins*, when none is listed twice."""
    for index, plugin_id in enumerate(plugins):
        if plugin_id in plugins[:index]:
            raise field_error(f'lists {plugin_id} twice')
    return plugins


#: Host-installed Claude Code plugins to copy into the image.
PluginIds = Annotated[
    tuple[Annotated[str, BeforeValidator(_plugin_id)], ...],
    BeforeValidator(_plugin_list),
    AfterValidator(_distinct),
]


class ImageSpec(FileModel):
    """
    The pipeline's toolchain image (``image:``, #38).

    Built once per recipe into a local sbx template, which every agent
    sandbox and the verify gate then boot from, instead of each one
    installing the same toolchain at run time.

    :param base: The image the build starts from (``image.from``); it
        must carry Omnigent's host, so it is the host image the server
        runs, e.g. ``ghcr.io/omnigent-ai/omnigent-host:v0.20.0``.
    :param setup: Shell run once, as root, in the build sandbox.
    :param cpus: CPUs for the build sandbox; ``None`` for sbx's default.
    :param memory: Memory for the build sandbox, e.g. ``"8g"``.
    :param timeout_s: How long the setup may run (``image.timeout``).
    :param claude_plugins: Host-installed Claude Code plugins copied
        into the image, each ``<name>@<marketplace>``.
    """

    base: Text = Field(
        validation_alias='from',
        description='the host image the build starts from',
    )
    setup: Text = Field(description='the shell that installs the toolchain')
    cpus: PositiveInt | None = None
    memory: Text | None = None
    timeout_s: PositiveNumber = Field(
        default=3600.0, validation_alias='timeout'
    )
    claude_plugins: PluginIds = ()


def image_tag(config: PipelineConfig) -> str | None:
    """
    The local template name a pipeline's image is built and booted as.

    :param config: The parsed pipeline.
    :returns: Its :func:`tag_for`, or ``None`` when the pipeline
        declares no image.
    :raises PipelineError: If a listed plugin is not installed on the
        host, or not safe to copy.
    """
    if config.image is None:
        return None
    return tag_for(config.name, config.image)


def tag_for(pipeline: str, spec: ImageSpec) -> str:
    """
    The local template name *spec* is built and booted as.

    Computed from the recipe alone, by whoever builds it: the runner
    itself, or the sbx service for a runner of its own user. The runner
    records it in the run's folder, which the server reads to give its
    agents the image. The fingerprint covers what the image IS: its
    base and its setup, not the resources it was built with.
    ``localhost/`` keeps sbx from reading the name as a Docker Hub
    repository.

    With ``claude_plugins``, the builder's installed copy of each
    plugin is read and its version and files are part of the
    fingerprint, so a plugin update names a new image.

    :param pipeline: The pipeline's name, already sanitized.
    :param spec: Its ``image:`` block.
    :returns: e.g. ``localhost/omni-sbx-discover:0123456789abcdef``.
    :raises PipelineError: If a listed plugin is not installed on the
        host, or not safe to copy.
    """
    recipe = f'{_IMAGE_FORMAT}\n{spec.base}\n{spec.setup}'
    if spec.claude_plugins:
        # Appended only when there are plugins, so an image without
        # them keeps the name it already has.
        try:
            plugins = [
                claude_plugins.resolve(plugin_id)
                for plugin_id in spec.claude_plugins
            ]
        except claude_plugins.PluginError as exc:
            raise PipelineError(f'image.claude_plugins: {exc}') from exc
        recipe += f'\nclaude_plugins:{claude_plugins.digest(plugins)}'
    digest = hashlib.sha256(recipe.encode()).hexdigest()[:16]
    return f'localhost/omni-sbx-{pipeline}:{digest}'


def _validate_image(config: PipelineConfig) -> None:
    """
    Refuse an ``image:`` beside a ``verify.image``.

    With both, which one the gate boots would be a guess.

    :param config: The assembled config.
    :raises PipelineError: When both are set.
    """
    if config.image is not None and config.verify is not None and (
        config.verify.image is not None
    ):
        raise PipelineError(
            'verify.image and image: are both set. With image:, the gate '
            'boots the pipeline image like every agent; remove '
            'verify.image.'
        )
