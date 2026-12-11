"""
A pipeline's image, as a runner asks the sbx service about it.

The recipe a request carries is checked against what the service
takes before it is sent, so a refusal names the limits rather than a
field.
"""

from __future__ import annotations

from dataclasses import dataclass

from pydantic import ValidationError

from sbx_omnigent import image, sbx_cli
from sbx_omnigent.pipeline.image_spec import ImageSpec
from sbx_omnigent.sbx_access.patterns import MAX_CPUS
from sbx_omnigent.sbx_access.protocol import (
    MAX_PLUGINS,
    MAX_SETUP,
    MAX_SETUP_S,
    Recipe,
    Reply,
)

#: Seconds the service may take beyond sbx's own budget for a call.
MARGIN_S = 10.0


@dataclass(frozen=True)
class ImageStatus:
    """
    The template a pipeline's image is built as, and whether it is.

    :param tag: The template's name.
    :param built: Whether sbx holds it.
    """

    tag: str
    built: bool


def recipe_of(spec: ImageSpec) -> Recipe:
    """
    *spec*, as a request carries it.

    :param spec: The pipeline's ``image:`` block.
    :returns: The recipe.
    :raises ImageError: If the service could not take it.
    """
    try:
        return Recipe(
            base=spec.base,
            setup=spec.setup,
            cpus=spec.cpus,
            memory=spec.memory,
            timeout_s=float(spec.timeout_s),
            claude_plugins=spec.claude_plugins,
        )
    except ValidationError as exc:
        raise image.ImageError(
            'the sbx service cannot build this image: it takes a setup '
            f'of at most {MAX_SETUP // 1024} KiB that runs at most '
            f'{MAX_SETUP_S / 3600:.0f} hours, at most {MAX_CPUS} CPUs, '
            f'memory like 8g, and at most {MAX_PLUGINS} plugins'
        ) from exc


def build_budget_s(spec: ImageSpec) -> float:
    """
    The longest one build of *spec* may take the service.

    :param spec: The pipeline's ``image:`` block.
    :returns: Seconds: every sbx call the build makes, at its budget.
    """
    plugins = (
        sbx_cli.MANAGE_TIMEOUT_S
        + sbx_cli.INSTALL_TIMEOUT_S * (len(spec.claude_plugins) + 1)
        if spec.claude_plugins
        else 0.0
    )
    return (
        sbx_cli.CREATE_TIMEOUT_S
        + sbx_cli.MANAGE_TIMEOUT_S * 3
        + spec.timeout_s
        + plugins
        + image.SAVE_TIMEOUT_S
        + MARGIN_S
    )


def tag_of(reply: Reply) -> str:
    """
    The tag a reply names.

    :param reply: The service's reply about an image.
    :returns: The tag.
    :raises ImageError: If it names none.
    """
    if reply.tag is None:
        raise image.ImageError('the sbx service did not name the image')
    return reply.tag
