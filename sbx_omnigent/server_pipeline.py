"""What ``omni-sbx server --pipeline`` does before the server starts.

The flag is the launcher's, not Omnigent's, so it is taken out of the
arguments before the stock CLI parses them. The pipeline's agents are
materialized as bundles the server registers at startup. A pipeline
with an ``image:`` names that image, through the environment, for the
sandbox config parse, which boots every agent from it, and has it built
in the background when it is missing.
"""

from __future__ import annotations

import os
import sys
import threading
from collections.abc import Callable
from pathlib import Path

from sbx_omnigent import image, registered_agents
from sbx_omnigent.pipeline.bundles import bundle_digests, materialize_agents
from sbx_omnigent.pipeline.errors import PipelineError
from sbx_omnigent.pipeline.image_spec import image_tag
from sbx_omnigent.pipeline.load import load_pipeline

#: Where a ``--pipeline`` config materializes its per-agent bundle dirs.
#: Under the user's home so the server can read them for its process
#: lifetime; replaced in place on each run of a given pipeline.
_PIPELINE_AGENTS_ROOT = Path.home() / '.sbx-swarm' / 'pipeline-agents'

#: The ``--pipeline`` file's image (``image:``, #38), set before the
#: server parses its sandbox config so that parse can boot agents from
#: it: the template name, and the base it is built from.
_PIPELINE_IMAGE_ENV = 'OMNI_SBX_PIPELINE_IMAGE'
#: The ``--pipeline`` file itself, so the sandbox config parse can build
#: its image when it is missing.
_PIPELINE_PATH_ENV = 'OMNI_SBX_PIPELINE_PATH'
_PIPELINE_IMAGE_BASE_ENV = 'OMNI_SBX_PIPELINE_IMAGE_BASE'
#: What the server registered for the ``--pipeline`` file, held until
#: the sandbox config parse knows where to publish it.
_PIPELINE_AGENTS_ENV = 'OMNI_SBX_PIPELINE_AGENTS'


def pipeline_agent_image(configured: str) -> str:
    """
    The image agents boot: the ``--pipeline`` file's, else the config's.

    A pipeline's ``image:`` is its toolchain, built from a host image;
    Omnigent's host inside it must match this server, so a base other
    than ``sandbox.sbx.image`` is pointed out. Advises only.

    :param configured: ``sandbox.sbx.image``, or its default.
    :returns: The template name every agent sandbox boots.
    """
    tag = os.environ.get(_PIPELINE_IMAGE_ENV)
    if not tag:
        return configured
    base = os.environ.get(_PIPELINE_IMAGE_BASE_ENV, '')
    if base != configured:
        print(
            f"[sbx-omnigent] NOTE: the pipeline's image.from ({base}) is "
            f"not 'sandbox.sbx.image' ({configured}). Agents boot the "
            f'pipeline image, so their Omnigent host is the one in '
            f'{base}; it must match this server.',
            file=sys.stderr,
        )
    return tag


#: The background thread that builds a missing pipeline image.
_IMAGE_BUILD_THREAD = 'sbx-omnigent-image-build'


def ensure_pipeline_image(
    egress_allow: tuple[str, ...], worktree_root: str | None
) -> None:
    """
    Start building the ``--pipeline`` file's image if it is missing.

    Every agent sandbox boots it with ``--pull never``, so until it
    exists no session can launch. Live, on a fresh recipe every session
    failed ("image ... is not cached locally") until a runner happened
    to build it, and a session whose launch failed kept failing after.

    The build runs in a background thread so the server starts at once:
    a session booting the image waits for it (the launcher waits on the
    build lock), and a runner that finds it missing waits for this build
    instead of starting another. When another process already holds the
    lock, it is the builder, and nothing is started here. A failed build
    is printed, recorded for the sessions waiting on it, and does not
    stop the server.

    :param egress_allow: Hosts the build may reach: the per-VM list.
    :param worktree_root: ``sbx.worktree_root``, where the build lock
        lives; ``None`` builds nothing.
    :raises ValueError: If the pipeline file cannot be read.
    """
    path = os.environ.get(_PIPELINE_PATH_ENV)
    if not path or not os.environ.get(_PIPELINE_IMAGE_ENV):
        return
    try:
        config = load_pipeline(path)
    except PipelineError as exc:
        raise ValueError(f'pipeline error: {exc}') from exc
    tag = image_tag(config)
    spec = config.image
    if tag is None or spec is None or worktree_root is None:
        return
    held = image.try_build_lock(worktree_root)
    if held is None:
        print(
            f'[sbx-omnigent] the pipeline image {tag} is being built by '
            f'another process; sessions wait for it.',
            file=sys.stderr,
        )
        return
    try:
        built = image.image_built(tag)
    except image.ImageError as exc:
        image.release_build_lock(held)
        print(
            f'[sbx-omnigent] could not check for the pipeline image {tag}: '
            f'{exc}',
            file=sys.stderr,
        )
        return
    if built:
        image.release_build_lock(held)
        return
    print(
        f'[sbx-omnigent] building the pipeline image {tag} from {spec.base} '
        f'in the background (often 10-20 minutes, once per recipe). The '
        f'server is up; sessions that boot the image wait for it.',
        file=sys.stderr,
    )

    def build() -> None:
        try:
            image.ensure_image(
                tag=tag,
                spec=spec,
                name=image.build_box_name(config.name),
                egress=egress_allow,
                worktree_root=worktree_root,
                held=held,
            )
        except image.ImageError as exc:
            print(
                f'[sbx-omnigent] could not build the pipeline image {tag}: '
                f'{exc}',
                file=sys.stderr,
            )
            return
        print(
            f'[sbx-omnigent] built the pipeline image {tag}', file=sys.stderr
        )

    # A daemon, so stopping the server never waits on a build. A build
    # cut short leaves its build sandbox behind, and the next start
    # builds again.
    threading.Thread(
        target=build, name=_IMAGE_BUILD_THREAD, daemon=True
    ).start()


def prepare_pipeline(
    egress_allow: tuple[str, ...], worktree_root: str | None
) -> None:
    """
    Ready the ``--pipeline`` file's image and record its agents.

    :param egress_allow: Hosts the image build may reach.
    :param worktree_root: ``sbx.worktree_root``; ``None`` builds and
        records nothing.
    :raises ValueError: If the pipeline file cannot be read, or the
        record cannot be written, which fails startup: a runner that
        cannot read the record refuses to run.
    """
    ensure_pipeline_image(egress_allow, worktree_root)
    publish_registered_agents(worktree_root)


def publish_registered_agents(worktree_root: str | None) -> None:
    """
    Publish what :func:`register_pipeline_agents` registered.

    Nothing is published when the server was started without
    ``--pipeline``.

    :param worktree_root: ``sbx.worktree_root``.
    :raises ValueError: If the record cannot be written.
    """
    held = os.environ.get(_PIPELINE_AGENTS_ENV)
    if held is None or worktree_root is None:
        return
    record = registered_agents.RegisteredAgents.model_validate_json(held)
    try:
        registered_agents.publish(worktree_root, record)
    except OSError as exc:
        raise ValueError(
            f'could not record the registered pipeline agents in '
            f"'sandbox.sbx.worktree_root' ({worktree_root}): {exc}"
        ) from exc


def extract_pipeline_flag(
    argv: list[str],
) -> tuple[list[str], str | None]:
    """
    Pull ``--pipeline PATH`` (``-P PATH`` / ``--pipeline=PATH``) out.

    The flag is ours, not Omnigent's, so it must be stripped before the
    stock CLI parses the rest.

    :param argv: Process args without ``argv[0]``.
    :returns: ``(cleaned_argv, pipeline_path_or_None)``; last wins.
    :raises SystemExit: When the flag is given with no path argument.
    """
    cleaned: list[str] = []
    pipeline: str | None = None
    i = 0
    while i < len(argv):
        tok = argv[i]
        if tok in ('--pipeline', '-P'):
            if i + 1 >= len(argv):
                raise SystemExit(f'{tok} requires a path argument')
            pipeline = argv[i + 1]
            i += 2
            continue
        if tok.startswith('--pipeline='):
            pipeline = tok.split('=', 1)[1]
            i += 1
            continue
        cleaned.append(tok)
        i += 1
    return cleaned, pipeline


def register_pipeline_agents(
    pipeline_path: str, *, register_dirs: Callable[[list[str]], None]
) -> dict[str, str]:
    """
    Materialize + register a pipeline's agents for server startup.

    Loads the ``pipeline.yaml``, writes each declared agent to a
    namespaced bundle dir under :data:`_PIPELINE_AGENTS_ROOT`, and
    appends those dirs to the builtin-agent env so the server registers
    them (deterministic ids) at app creation — the only way a managed,
    model-pinnable pipeline agent reaches the server. A pipeline with an
    ``image:`` also names its image for the sandbox config parse, so
    every agent boots it (#38).

    :param pipeline_path: Path to the pipeline file.
    :param register_dirs: Appends agent directories to the ones the
        server registers at startup.
    :returns: ``{agent_name: namespaced_spec_name}``.
    :raises SystemExit: On a load/materialize error (fail loud at
        startup, pointing at the config).
    """
    try:
        config = load_pipeline(pipeline_path)
        dest = _PIPELINE_AGENTS_ROOT / config.name
        mapping = materialize_agents(config, dest)
        registered = registered_agents.RegisteredAgents(
            pipeline=config.name, agents=bundle_digests(config)
        )
    except PipelineError as exc:
        raise SystemExit(f'pipeline error: {exc}') from exc
    os.environ[_PIPELINE_AGENTS_ENV] = registered.model_dump_json()
    tag = image_tag(config)
    if tag is not None and config.image is not None:
        os.environ[_PIPELINE_IMAGE_ENV] = tag
        os.environ[_PIPELINE_IMAGE_BASE_ENV] = config.image.base
        os.environ[_PIPELINE_PATH_ENV] = os.path.abspath(pipeline_path)
    else:
        os.environ.pop(_PIPELINE_IMAGE_ENV, None)
        os.environ.pop(_PIPELINE_IMAGE_BASE_ENV, None)
        os.environ.pop(_PIPELINE_PATH_ENV, None)
    register_dirs(sorted(str(dest / spec) for spec in mapping.values()))
    return mapping
