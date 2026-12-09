"""
The pipeline images the sbx service builds for its callers.

The service names each image itself, from the recipe it builds (see
:func:`sbx_omnigent.pipeline.image_spec.tag_for`), so a tag always
means its recipe: a caller cannot save a build under a tag another
project's pipeline boots. Plugins come from the service's user's
Claude Code installs, the user every image was built as before the
service.

A build sandbox is guarded like every VM the service makes (see
:mod:`sbx_omnigent.sbx_access.vms`): named for the caller's project,
charged to room the caller set aside, and scoped by the operator's
allowlist.

One build per tag at a time, in this process: a second runner of the
same pipeline waits for the first build rather than building the same
image again. Builds of different tags never wait for each other, so
one project's long build cannot hold another's back. A runner of the
server's own user, which builds without the service, takes the lock
file in the worktree root instead (see :mod:`sbx_omnigent.image`); a
build of the same tag by both at once saves the same recipe twice.
"""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Protocol

from pydantic import ValidationError

from sbx_omnigent import egress, image
from sbx_omnigent.pipeline.errors import PipelineError
from sbx_omnigent.pipeline.image_spec import ImageSpec, tag_for
from sbx_omnigent.pipeline.refusals import refusal
from sbx_omnigent.sbx_access import names
from sbx_omnigent.sbx_access.config import Caller
from sbx_omnigent.sbx_access.protocol import (
    BuildImage,
    ImageState,
    Recipe,
    Reply,
)
from sbx_omnigent.sbx_access.vms import Vms, not_yours
from sbx_omnigent.vm_budget.record import BudgetError


class Build(Protocol):
    """Builds an image: :func:`sbx_omnigent.image.build_image`."""

    def __call__(
        self,
        *,
        tag: str,
        spec: ImageSpec,
        name: str,
        egress: tuple[str, ...],
    ) -> None:
        """See :func:`sbx_omnigent.image.build_image`."""


class TagLocks:
    """
    One lock per tag, kept only while someone holds or waits for it.

    A lock per tag ever asked about would grow with every recipe a
    caller sends; each is dropped once nobody needs it.
    """

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._locks: dict[str, tuple[threading.Lock, int]] = {}

    @contextlib.contextmanager
    def held(self, tag: str) -> Iterator[None]:
        """
        Hold *tag*'s lock for the block, waiting for whoever holds it.

        :param tag: The image's tag.
        """
        with self._guard:
            lock, users = self._locks.get(tag, (threading.Lock(), 0))
            self._locks[tag] = (lock, users + 1)
        try:
            with lock:
                yield
        finally:
            with self._guard:
                lock, users = self._locks[tag]
                if users == 1:
                    del self._locks[tag]
                else:
                    self._locks[tag] = (lock, users - 1)

    def waiting(self) -> int:
        """:returns: How many tags someone holds or waits for."""
        with self._guard:
            return len(self._locks)


@dataclass(frozen=True)
class Images:
    """
    What the service needs to build images.

    :param tag: Names the image a recipe builds.
    :param built: Whether sbx's template store holds a tag.
    :param build: Builds one.
    :param locks: One build per tag at a time.
    """

    tag: Callable[[str, ImageSpec], str] = tag_for
    built: Callable[[str], bool] = image.image_built
    build: Build = image.build_image
    locks: TagLocks = field(default_factory=TagLocks)


def image_state(request: ImageState, images: Images) -> Reply:
    """
    The tag a recipe builds, and whether it is built.

    :param request: The question.
    :param images: The image work.
    :returns: The tag and whether sbx holds it, or why not.
    """
    try:
        tag = images.tag(request.pipeline, _spec(request.recipe))
        with images.locks.held(tag):
            built = images.built(tag)
    except (PipelineError, image.ImageError) as exc:
        return Reply(ok=False, error=str(exc))
    return Reply(ok=True, tag=tag, built=built)


def build_image(
    request: BuildImage, caller: Caller, vms: Vms, images: Images
) -> Reply:
    """
    Build a recipe's image, unless it is built once the lock is held.

    :param request: The build.
    :param caller: Who asked.
    :param vms: The VM work: the budget and the allowlist.
    :param images: The image work.
    :returns: The tag, or why it could not be built.
    """
    if not names.is_callers(request.sandbox, 'image-build', caller.project):
        return not_yours(request.sandbox, 'image-build', caller)
    try:
        spec = _spec(request.recipe)
        tag = images.tag(request.pipeline, spec)
        with images.locks.held(tag):
            if not images.built(tag):
                allowlist = vms.allowlist()
                with vms.made_for(caller.uid, request.sandbox, spec.memory):
                    images.build(
                        tag=tag, spec=spec, name=request.sandbox,
                        egress=allowlist,
                    )
    except (
        PipelineError, image.ImageError, egress.PolicyError, BudgetError
    ) as exc:
        return Reply(ok=False, error=str(exc))
    return Reply(ok=True, tag=tag, built=True)


def _spec(recipe: Recipe) -> ImageSpec:
    """
    The ``image:`` block a recipe carries.

    :param recipe: As the request carries it.
    :returns: The block.
    :raises PipelineError: If the pipeline loader would refuse it.
    """
    try:
        return ImageSpec(
            base=recipe.base,
            setup=recipe.setup,
            cpus=recipe.cpus,
            memory=recipe.memory,
            timeout_s=recipe.timeout_s,
            claude_plugins=recipe.claude_plugins,
        )
    except ValidationError as exc:
        refused = refusal(exc, recipe.model_dump())
        raise PipelineError(f'image: {refused}') from exc
