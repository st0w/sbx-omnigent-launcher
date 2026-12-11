"""
Asking the sbx service about the host sbx runs on.

The service answers with numbers only: free space, how many VM images
sbx holds and their size, and the state of agy's token harvester. It
never sends a path, a file or the token.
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
        harvester.
    """

    model_config = ConfigDict(frozen=True, extra='forbid')

    call: Literal['host']
    what: Literal['disk', 'agy']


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
