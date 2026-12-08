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
    StrictStr,
    TypeAdapter,
    ValidationError,
)

#: The longest request line the service reads.
MAX_REQUEST = 64 * 1024

#: The longest reply line a caller reads.
MAX_REPLY = 1024 * 1024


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


Request = Annotated[Probe | ListSandboxes, Field(discriminator='call')]

_REQUEST: TypeAdapter[Probe | ListSandboxes] = TypeAdapter(Request)


class Reply(BaseModel):
    """
    The service's answer.

    :param ok: Whether the call succeeded.
    :param error: Why not, when it did not.
    :param sandboxes: The names a listing found.
    """

    model_config = ConfigDict(frozen=True, extra='ignore')

    ok: StrictBool
    error: StrictStr | None = None
    sandboxes: tuple[StrictStr, ...] | None = None


def read_request(line: bytes) -> Probe | ListSandboxes:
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
    return 'the request is malformed'


def write_request(asked: Probe | ListSandboxes) -> bytes:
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
