"""
Which agent each of a pipeline's agents runs as.

The runner installs every agent at the start of each run, from the
pipeline file as it is then, through Omnigent's ``POST /v1/agents``.
Each is installed as the runner's own account, under
:func:`~sbx_omnigent.pipeline.bundles.installed_agent_name`, so a
prompt, context or skills edit reaches the next run without restarting
the server. Reinstalling replaces the agent's bundle; a session already
running keeps the one it started with.
"""

from __future__ import annotations

import io
import json
import secrets
import tarfile
import tempfile
from pathlib import Path

import click
from pydantic import BaseModel, ConfigDict, StrictStr, ValidationError

from sbx_omnigent.pipeline.bundles import (
    installed_agent_name,
    materialize_agents,
)
from sbx_omnigent.pipeline.model import PipelineConfig
from sbx_omnigent.runner.errors import PipelineRunError
from sbx_omnigent.swarm_session import Transport

#: How long one install may take: the server validates the bundle.
_INSTALL_TIMEOUT_S = 120.0


class InstalledAgent(BaseModel):
    """
    The agent ``POST /v1/agents`` installed.

    Another program's reply, so keys it adds are ignored.

    :param id: The agent's id, which sessions are created with.
    :param name: The name it was installed under.
    """

    model_config = ConfigDict(frozen=True, extra='ignore')

    id: StrictStr
    name: StrictStr


class AgentInstaller:
    """
    Installs agent bundles as the account the run signed in as.

    :param server: The server URL.
    :param transport: The run's signed-in transport.
    """

    def __init__(self, server: str, transport: Transport) -> None:
        self._url = f'{server.rstrip("/")}/v1/agents'
        self._transport = transport

    def install(self, name: str, bundle: bytes) -> InstalledAgent:
        """
        Install one bundle, or replace the bundle of the same name.

        :param name: The name the bundle's spec declares, for messages.
        :param bundle: The bundle, a gzipped tarball.
        :returns: The installed agent.
        :raises PipelineRunError: When the server refuses it or its
            reply is not an agent.
        """
        boundary = secrets.token_hex(16)
        status, data = self._transport.request(
            'POST',
            self._url,
            headers={
                'Content-Type': f'multipart/form-data; boundary={boundary}',
                'Accept': 'application/json',
            },
            body=_multipart(boundary, bundle),
            timeout=_INSTALL_TIMEOUT_S,
        )
        if status not in (200, 201):
            raise PipelineRunError(_refusal(name, status, data))
        try:
            agent = InstalledAgent.model_validate_json(data)
        except ValidationError:
            raise PipelineRunError(
                f'installing agent {name!r}: the server replied with '
                f'something that is not an agent'
            ) from None
        if agent.name != name:
            raise PipelineRunError(
                f'installing agent {name!r}: the server installed '
                f'{agent.name!r} instead'
            )
        return agent


def install_agents(
    config: PipelineConfig, installer: AgentInstaller
) -> dict[str, str]:
    """
    Install every agent the pipeline declares, as the file says now.

    :param config: The parsed pipeline.
    :param installer: Installs each bundle.
    :returns: ``{agent_name: agent_id}``.
    :raises PipelineRunError: When the server refuses an agent.
    :raises PipelineError: When a bundle cannot be written.
    """
    ids: dict[str, str] = {}
    with tempfile.TemporaryDirectory(prefix='sbx-agents-') as tmp:
        names = materialize_agents(config, tmp, name_of=installed_agent_name)
        for agent_name, spec_name in names.items():
            bundle = _tarball(Path(tmp) / spec_name)
            ids[agent_name] = installer.install(spec_name, bundle).id
    click.echo(
        f'[agents] installed {len(ids)} agent(s) from the pipeline file '
        f'as {installed_agent_name(config.name, "<agent>")}'
    )
    return ids


def _tarball(bundle_dir: Path) -> bytes:
    """
    A bundle directory as the gzipped tarball Omnigent installs.

    Files only, in a fixed order, links followed (the server refuses
    link members), with no owner or time: the same bundle is the same
    bytes, and nothing about this host travels with it.

    :param bundle_dir: The materialized bundle.
    :returns: The tarball.
    """
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode='w:gz', dereference=True) as tar:
        for path in sorted(bundle_dir.rglob('*')):
            if path.is_file():
                tar.add(
                    path,
                    arcname=path.relative_to(bundle_dir).as_posix(),
                    recursive=False,
                    filter=_anonymous,
                )
    return buf.getvalue()


def _anonymous(info: tarfile.TarInfo) -> tarfile.TarInfo:
    """:returns: *info* with no owner and no modification time."""
    info.uid = info.gid = 0
    info.uname = info.gname = ''
    info.mtime = 0
    return info


def _multipart(boundary: str, bundle: bytes) -> bytes:
    """
    A ``multipart/form-data`` body with the one ``bundle`` part.

    :param boundary: A boundary that does not occur in *bundle*.
    :param bundle: The tarball.
    :returns: The body.
    """
    return b''.join((
        f'--{boundary}\r\n'.encode(),
        b'Content-Disposition: form-data; name="bundle"; '
        b'filename="bundle.tar.gz"\r\n',
        b'Content-Type: application/gzip\r\n\r\n',
        bundle,
        f'\r\n--{boundary}--\r\n'.encode(),
    ))


def _refusal(name: str, status: int, data: bytes) -> str:
    """
    What to tell the operator when the server refused an agent.

    :param name: The agent's installed name.
    :param status: The HTTP status.
    :param data: The response body.
    :returns: The message.
    """
    detail = _server_message(data)
    if status == 404:
        return (
            f'installing agent {name!r}: this Omnigent server does not '
            f'install agents for a run ({detail}). The runner installs '
            f'each pipeline agent at the start of every run, which needs '
            f'an agent store that keeps user agents.'
        )
    if status == 409:
        return (
            f'installing agent {name!r}: the server refused it '
            f'({detail}). Another agent already holds that name.'
        )
    return f'installing agent {name!r}: HTTP {status}: {detail}'


def _server_message(data: bytes) -> str:
    """
    The message in an Omnigent error body, or the body itself.

    :param data: The response body.
    :returns: At most 500 characters.
    """
    text = data.decode('utf-8', errors='replace')
    try:
        doc = json.loads(text)
    except ValueError:
        return text[:500]
    error = doc.get('error') if isinstance(doc, dict) else None
    detail = doc.get('detail') if isinstance(doc, dict) else None
    if isinstance(error, dict) and isinstance(error.get('message'), str):
        return str(error['message'])[:500]
    if isinstance(detail, str):
        return detail[:500]
    return text[:500]
