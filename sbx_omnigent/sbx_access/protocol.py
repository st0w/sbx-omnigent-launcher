"""
What the sbx service and its callers say to each other.

One request per connection: a JSON object on one line, answered by
one JSON object on one line. A request names what it wants done and
never an sbx command line: the service builds every command itself.
"""

from __future__ import annotations

import json
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictFloat,
    StrictInt,
    StrictStr,
    TypeAdapter,
    ValidationError,
)

from sbx_omnigent.sbx_access.gate_protocol import GateResult, RunGate
from sbx_omnigent.sbx_access.host_protocol import (
    AgyState,
    AskHost,
    CodexLogin,
    CodexState,
    DiskState,
)
from sbx_omnigent.sbx_access.patterns import IMAGE, MAX_CPUS, MEMORY, SANDBOX
from sbx_omnigent.sbx_access.tree_protocol import ShareTree

#: The longest request line the service reads.
MAX_REQUEST = 64 * 1024

#: The longest reply line a caller reads: a gate's output fits.
MAX_REPLY = 4 * 1024 * 1024


class ProtocolError(Exception):
    """A request or reply that cannot be read."""


class Probe(BaseModel):
    """Whether sbx answers."""

    model_config = ConfigDict(frozen=True, extra='forbid')

    call: Literal['probe']


class ListSandboxes(BaseModel):
    """The sandboxes the service's sbx lists."""

    model_config = ConfigDict(frozen=True, extra='forbid')

    call: Literal['list']


class WhoAmI(BaseModel):
    """The caller's project, which every VM made for it is named by."""

    model_config = ConfigDict(frozen=True, extra='forbid')

    call: Literal['caller']


#: One host, as a pipeline's ``egress:`` declares it: a name or IPv4
#: address with an optional port. Never a flag, a pattern or a list.
_HOST = (
    r'^(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)*'
    r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?'
    r'(?::[1-9][0-9]{0,4})?$'
)

#: The most hosts one check asks about.
MAX_HOSTS = 64


class CheckEgress(BaseModel):
    """
    Whether VMs scoped like the gate may reach each host.

    The allowlist the check sandbox gets is the operator's, which the
    service reads itself; a caller cannot name one.

    :param sandbox: The check sandbox's name, the caller's to make
        (see :mod:`sbx_omnigent.sbx_access.names`).
    :param image: The image to make it from.
    :param hosts: The pipeline's declared hosts.
    """

    model_config = ConfigDict(frozen=True, extra='forbid')

    call: Literal['check-egress']
    sandbox: StrictStr = Field(pattern=SANDBOX)
    image: StrictStr = Field(pattern=IMAGE)
    hosts: tuple[Annotated[StrictStr, Field(pattern=_HOST)], ...] = Field(
        min_length=1, max_length=MAX_HOSTS
    )


#: A pipeline's name, as the pipeline loader sanitizes it.
_PIPELINE = r'^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$'

#: A Claude Code plugin id, ``<name>@<marketplace>``.
_PLUGIN = r'^[a-z0-9][a-z0-9._-]{0,99}@[a-z0-9][a-z0-9._-]{0,99}$'

#: The longest image setup a request carries.
MAX_SETUP = 48 * 1024

#: The longest an image setup may run: a day.
MAX_SETUP_S = 86400.0

#: The most Claude Code plugins one image may carry.
MAX_PLUGINS = 32


class Recipe(BaseModel):
    """
    A pipeline's ``image:`` block, as a request carries it.

    :param base: The image the build starts from.
    :param setup: The shell run once, as root, in the build sandbox.
    :param cpus: CPUs for the build sandbox; ``None`` for sbx's
        default.
    :param memory: Its memory; ``None`` for sbx's default.
    :param timeout_s: How long the setup may run.
    :param claude_plugins: Plugins of the service's user's Claude Code
        to copy in.
    """

    model_config = ConfigDict(frozen=True, extra='forbid')

    base: StrictStr = Field(pattern=IMAGE)
    setup: StrictStr = Field(min_length=1, max_length=MAX_SETUP)
    cpus: StrictInt | None = Field(default=None, ge=1, le=MAX_CPUS)
    memory: StrictStr | None = Field(default=None, pattern=MEMORY)
    timeout_s: StrictFloat = Field(gt=0, le=MAX_SETUP_S)
    claude_plugins: tuple[
        Annotated[StrictStr, Field(pattern=_PLUGIN)], ...
    ] = Field(default=(), max_length=MAX_PLUGINS)


class ImageState(BaseModel):
    """
    The tag a pipeline's image is built as, and whether it is built.

    A build of that tag already under way is waited for, so a second
    runner of the pipeline reuses it rather than setting room aside to
    build it again.

    :param pipeline: The pipeline's name.
    :param recipe: Its ``image:`` block.
    """

    model_config = ConfigDict(frozen=True, extra='forbid')

    call: Literal['image']
    pipeline: StrictStr = Field(pattern=_PIPELINE)
    recipe: Recipe


class BuildImage(BaseModel):
    """
    Build a pipeline's image, unless it is built by then.

    The service names the image itself, from the recipe, so a caller
    cannot save a build under a name another pipeline boots. The
    allowlist the build sandbox gets is the operator's.

    :param sandbox: The build sandbox's name, the caller's to make
        (see :mod:`sbx_omnigent.sbx_access.names`).
    :param pipeline: The pipeline's name.
    :param recipe: Its ``image:`` block.
    """

    model_config = ConfigDict(frozen=True, extra='forbid')

    call: Literal['build-image']
    sandbox: StrictStr = Field(pattern=SANDBOX)
    pipeline: StrictStr = Field(pattern=_PIPELINE)
    recipe: Recipe


class ReadVm(BaseModel):
    """
    Read one of the caller's agent VMs, with a script the service holds.

    Agent VMs are the server's, named by it, so the name says nothing
    about whose a VM is: the service reads one only when it mounts a
    folder under the caller's run root.

    :param sandbox: The VM's name.
    :param what: The read: its TUI pane, its harness CLI versions, or
        the authentication failure its runner log shows.
    """

    model_config = ConfigDict(frozen=True, extra='forbid')

    call: Literal['read-vm']
    sandbox: StrictStr = Field(pattern=SANDBOX)
    what: Literal['pane', 'versions', 'auth-failure']


#: Every request the service answers.
AnyRequest = (
    Probe
    | ListSandboxes
    | WhoAmI
    | CheckEgress
    | ImageState
    | BuildImage
    | RunGate
    | ReadVm
    | AskHost
    | ShareTree
)

Request = Annotated[AnyRequest, Field(discriminator='call')]

_REQUEST: TypeAdapter[AnyRequest] = TypeAdapter(Request)


class Verdict(BaseModel):
    """
    What sbx's authorizer says about one host.

    :param host: The host.
    :param allowed: Whether a VM scoped like the gate may reach it.
    :param reason: sbx's reason for a deny; empty when allowed.
    """

    model_config = ConfigDict(frozen=True, extra='ignore')

    host: StrictStr
    allowed: StrictBool
    reason: StrictStr


class Reply(BaseModel):
    """
    The service's answer.

    :param ok: Whether the call succeeded.
    :param error: Why not, when it did not.
    :param sandboxes: The names a listing found.
    :param project: The caller's project.
    :param verdicts: An egress check's verdict on each host.
    :param tag: The template a pipeline's image is built as.
    :param built: Whether that template exists.
    :param gate: What a verify gate's steps did.
    :param text: What a read of a VM found, when it found something:
        its pane, or the authentication failure its log shows.
    :param versions: The harness CLI versions a read of a VM found.
    :param disk: The disk sbx keeps its VM images on.
    :param agy: agy's token harvester.
    :param codex: The Codex credential the server gives agent VMs.
    :param codex_login: Whether the Codex server accepts it.
    :param shared: How many files and folders a share of a tree gave
        the caller access to.
    """

    model_config = ConfigDict(frozen=True, extra='ignore')

    ok: StrictBool
    error: StrictStr | None = None
    sandboxes: tuple[StrictStr, ...] | None = None
    project: StrictStr | None = None
    verdicts: tuple[Verdict, ...] | None = None
    tag: StrictStr | None = None
    built: StrictBool | None = None
    gate: GateResult | None = None
    text: StrictStr | None = None
    versions: dict[StrictStr, StrictStr] | None = None
    disk: DiskState | None = None
    agy: AgyState | None = None
    codex: CodexState | None = None
    codex_login: CodexLogin | None = None
    shared: StrictInt | None = None


def read_request(line: bytes) -> AnyRequest:
    """
    Read one request line.

    :param line: The line, without its newline.
    :returns: The request.
    :raises ProtocolError: If it is not a request the service knows.
    """
    try:
        raw = json.loads(line)
    except ValueError as exc:
        raise ProtocolError('the request is not JSON') from exc
    try:
        return _REQUEST.validate_python(raw)
    except ValidationError as exc:
        raise ProtocolError(_request_problem(exc, raw)) from exc


def _request_problem(exc: ValidationError, raw: object) -> str:
    """
    Say what is wrong with a request, in the launcher's words.

    :param exc: pydantic's refusal.
    :param raw: The request as parsed.
    :returns: The first problem.
    """
    error = exc.errors()[0]
    kind = error['type']
    if kind == 'model_attributes_type' or not isinstance(raw, dict):
        return 'the request is not a JSON object'
    if kind == 'union_tag_not_found':
        return 'the request names no call'
    if kind == 'union_tag_invalid':
        return f'there is no call {raw.get("call")!r}'
    if kind == 'extra_forbidden':
        return f'the request has an unknown key {error["loc"][-1]!r}'
    if kind == 'missing':
        return f'the request has no {error["loc"][-1]!r}'
    if len(error['loc']) > 1:
        return f'the request has a malformed {error["loc"][1]!r}'
    return 'the request is malformed'


def write_request(asked: AnyRequest) -> bytes:
    """
    One request, as the line a caller sends.

    :param asked: The request.
    :returns: The line, with its newline.
    """
    line = asked.model_dump_json().encode()
    return line + b'\n'


def read_reply(line: bytes) -> Reply:
    """
    Read the service's reply.

    :param line: The line, without its newline.
    :returns: The reply.
    :raises ProtocolError: If it is not a reply.
    """
    try:
        return Reply.model_validate_json(line)
    except ValidationError as exc:
        raise ProtocolError('the sbx service sent a malformed reply') from exc


def write_reply(reply: Reply) -> bytes:
    """
    One reply, as the line the service sends.

    :param reply: The reply.
    :returns: The line, with its newline.
    """
    return reply.model_dump_json(exclude_none=True).encode() + b'\n'
