"""The ``image:`` block, and the tag of the image it builds."""

from __future__ import annotations

import hashlib

from sbx_omnigent import claude_plugins
from sbx_omnigent.pipeline.errors import PipelineError
from sbx_omnigent.pipeline.fields import _opt_str, _require_mapping
from sbx_omnigent.pipeline.model import ImageSpec, PipelineConfig

#: Bumped when what goes into an image changes for a reason other than
#: its recipe, so every pipeline's image is rebuilt once.
_IMAGE_FORMAT = 'omni-sbx-image-v1'


#: The keys an ``image:`` block may have.
_IMAGE_KEYS = frozenset(
    {'from', 'setup', 'cpus', 'memory', 'timeout', 'claude_plugins'}
)


def image_tag(config: PipelineConfig) -> str | None:
    """
    The local template name a pipeline's image is built and booted as.

    Computed from the pipeline file alone, so the server (which gives
    its agents the image) and the runner (which builds it) agree
    without talking to each other. The fingerprint covers what the
    image IS: its base and its setup, not the resources it was built
    with. ``localhost/`` keeps sbx from reading the name as a Docker Hub
    repository.

    With ``claude_plugins``, the host's installed copy of each plugin is
    read and its version and files are part of the fingerprint, so a
    plugin update names a new image.

    :param config: The parsed pipeline.
    :returns: e.g. ``localhost/omni-sbx-discover:0123456789abcdef``, or
        ``None`` when the pipeline declares no image.
    :raises PipelineError: If a listed plugin is not installed on the
        host, or not safe to copy.
    """
    if config.image is None:
        return None
    recipe = f'{_IMAGE_FORMAT}\n{config.image.base}\n{config.image.setup}'
    if config.image.claude_plugins:
        # Appended only when there are plugins, so an image without
        # them keeps the name it already has.
        try:
            plugins = [
                claude_plugins.resolve(plugin_id)
                for plugin_id in config.image.claude_plugins
            ]
        except claude_plugins.PluginError as exc:
            raise PipelineError(f'image.claude_plugins: {exc}') from exc
        recipe += f'\nclaude_plugins:{claude_plugins.digest(plugins)}'
    digest = hashlib.sha256(recipe.encode()).hexdigest()[:16]
    return f'localhost/omni-sbx-{config.name}:{digest}'


def _parse_image(raw: object) -> ImageSpec | None:
    """
    Parse the optional ``image:`` block.

    :param raw: The raw field, or ``None`` for no image.
    :returns: The :class:`ImageSpec`, or ``None``.
    :raises PipelineError: On a malformed block, a missing ``from`` or
        ``setup``, an unknown key, or a bad resource.
    """
    if raw is None:
        return None
    entry = _require_mapping(raw, 'image')
    unknown = sorted(str(key) for key in entry if key not in _IMAGE_KEYS)
    if unknown:
        raise PipelineError(
            f'image: unknown key(s) {", ".join(repr(k) for k in unknown)}; '
            f'expected from, setup, cpus, memory, timeout, claude_plugins'
        )
    base = _opt_str(entry.get('from'), 'image.from')
    if base is None:
        raise PipelineError(
            'image.from is required: the host image the build starts from'
        )
    setup = entry.get('setup')
    if not isinstance(setup, str) or not setup.strip():
        raise PipelineError(
            'image.setup is required: the shell that installs the toolchain'
        )
    cpus = entry.get('cpus')
    if cpus is not None and (
        isinstance(cpus, bool) or not isinstance(cpus, int) or cpus < 1
    ):
        raise PipelineError('image.cpus must be a positive integer')
    memory = entry.get('memory')
    if memory is not None and (
        not isinstance(memory, str) or not memory.strip()
    ):
        raise PipelineError('image.memory must be a non-empty string')
    timeout = entry.get('timeout')
    if timeout is not None and (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or timeout <= 0
    ):
        raise PipelineError('image.timeout must be a positive number')
    plugins = _parse_claude_plugins(entry.get('claude_plugins'))
    return ImageSpec(
        base=base,
        setup=setup.strip(),
        cpus=cpus,
        memory=memory.strip() if memory else None,
        timeout_s=float(timeout) if timeout is not None else 3600.0,
        claude_plugins=plugins,
    )


def _parse_claude_plugins(raw: object) -> tuple[str, ...]:
    """
    Parse ``image.claude_plugins``: host-installed plugins to copy in.

    :param raw: The raw field, or ``None``.
    :returns: The plugin ids, in order.
    :raises PipelineError: If it is not a list of distinct
        ``<name>@<marketplace>`` ids.
    """
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise PipelineError(
            'image.claude_plugins must be a list, like '
            '[claude-security@claude-plugins-official]'
        )
    out: list[str] = []
    for item in raw:
        try:
            plugin_id = claude_plugins.validate_plugin_id(item)
        except ValueError as exc:
            raise PipelineError(f'image.claude_plugins: {exc}') from exc
        if plugin_id in out:
            raise PipelineError(
                f'image.claude_plugins lists {plugin_id} twice'
            )
        out.append(plugin_id)
    return tuple(out)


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
