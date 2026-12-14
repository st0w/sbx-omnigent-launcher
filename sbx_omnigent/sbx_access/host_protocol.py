"""
Asking the sbx service about the host sbx runs on.

The service answers with numbers only: free space, how many VM images
sbx holds and their size, the state of agy's token harvester, when its
user's Codex access token expires and whether the Codex server accepts
its login. It never sends a path, a file or a token.
"""

from __future__ import annotations

from typing import Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictFloat,
    StrictInt,
)


class AskHost(BaseModel):
    """
    A fact about sbx's host.

    :param what: ``disk``, for the free space where sbx keeps its VM
        images and the images it holds; ``agy``, for agy's token
        harvester; ``codex``, for the Codex credential the server
        gives agent VMs; ``codex-login``, for whether the Codex server
        accepts it.
    """

    model_config = ConfigDict(frozen=True, extra='forbid')

    call: Literal['host']
    what: Literal['disk', 'agy', 'codex', 'codex-login']


class DiskState(BaseModel):
    """
    The disk sbx keeps its VM images on.

    :param free: Bytes free there.
    :param layers: VM images sbx holds.
    :param layer_bytes: Bytes they allocate.
    """

    model_config = ConfigDict(frozen=True, extra='ignore')

    free: StrictInt = Field(ge=0)
    layers: StrictInt = Field(ge=0)
    layer_bytes: StrictInt = Field(ge=0)


class AgyState(BaseModel):
    """
    agy's token harvester, as the user who runs sbx sees it.

    :param age_s: Seconds since the token was last harvested, or
        ``None`` when it never was.
    :param running: Whether a harvester is running.
    """

    model_config = ConfigDict(frozen=True, extra='ignore')

    running: StrictBool
    #: Absent from a reply when ``None``: replies leave out empty
    #: fields.
    age_s: StrictFloat | None = None


class CodexState(BaseModel):
    """
    The Codex credential of the user who runs sbx, who is the server's:
    the server gives agent VMs its access token.

    :param found: Whether a usable credential is there.
    :param expires_at: When its access token expires, in seconds since
        the epoch; ``None`` when none was found, or its expiry cannot be
        read.
    """

    model_config = ConfigDict(frozen=True, extra='ignore')

    found: StrictBool
    #: Absent from a reply when ``None``: replies leave out empty
    #: fields.
    expires_at: StrictFloat | None = None


class CodexLogin(BaseModel):
    """
    Whether the Codex server accepts that user's login.

    :param status: ``ok``; ``rejected``, when ``codex doctor``'s
        authenticated handshake failed; ``unknown``, when the check
        could not be made.
    """

    model_config = ConfigDict(frozen=True, extra='ignore')

    status: Literal['ok', 'rejected', 'unknown']
