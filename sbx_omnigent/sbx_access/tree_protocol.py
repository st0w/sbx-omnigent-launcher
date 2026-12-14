"""
A runner asking the sbx service for the files its VMs wrote.

sbx writes what an agent VM changes as the server's user, without the
access-control list of the folder it lands in, so the runner whose run
root it is cannot read it, and its commit fails. The service runs as
that user, the only one besides root who can change those files, and
gives the runner access to them on request.
"""

from __future__ import annotations

import posixpath
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictStr, field_validator

#: The longest path a request names.
MAX_PATH = 4096

#: An absolute path of plain names: letters, digits, ``.``, ``_`` and
#: ``-``.
_PATH = r'^(?:/[A-Za-z0-9._-]+)+$'


class ShareTree(BaseModel):
    """
    Give the caller access to what the service's user wrote in a tree.

    :param path: The tree, at or below the caller's run root. The
        service takes the run root from its own config, never from the
        request, and refuses a path outside it.
    """

    model_config = ConfigDict(frozen=True, extra='forbid')

    call: Literal['share-tree']
    path: StrictStr = Field(pattern=_PATH, max_length=MAX_PATH)

    @field_validator('path')
    @classmethod
    def _plain(cls, value: str) -> str:
        if posixpath.normpath(value) != value:
            raise ValueError('must be written plainly, without . or ..')
        return value
