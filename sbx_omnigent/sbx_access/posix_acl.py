"""
A file's POSIX access ACL, as the kernel stores it in an xattr.

The standard library reads and writes extended attributes but has no
ACL library, and the sbx service needs exactly one change: give one
user access to a file its own user owns. The format is the kernel's
(``include/uapi/linux/posix_acl_xattr.h``): a little-endian version,
then one tag, permission and id per entry, ordered by tag and then id.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass

#: The attribute the kernel keeps a file's access ACL in.
XATTR = 'system.posix_acl_access'

_VERSION = 2
_HEADER = struct.Struct('<I')
_ENTRY = struct.Struct('<HHI')

USER_OBJ = 0x01
USER = 0x02
GROUP_OBJ = 0x04
GROUP = 0x08
MASK = 0x10
OTHER = 0x20

#: The id of an entry that names no user or group.
NO_ID = 0xFFFFFFFF

_TAGS = frozenset({USER_OBJ, USER, GROUP_OBJ, GROUP, MASK, OTHER})

#: The entries the mask limits: every one but the owner's and other's.
_GROUP_CLASS = frozenset({USER, GROUP_OBJ, GROUP})


class AclError(Exception):
    """An ACL this module will not read."""


@dataclass(frozen=True, order=True)
class Entry:
    """
    One entry of an ACL.

    :param tag: Whose entry it is: one of the tags above.
    :param id: The uid or gid a ``USER`` or ``GROUP`` entry names;
        :data:`NO_ID` for the others.
    :param perm: Its permissions, ``rwx`` as the bits 4, 2 and 1.
    """

    tag: int
    id: int
    perm: int


def decode(blob: bytes) -> tuple[Entry, ...]:
    """
    Read an ACL from its xattr.

    :param blob: The attribute's value.
    :returns: Its entries.
    :raises AclError: If it is not an ACL of the kernel's format.
    """
    if len(blob) < _HEADER.size or (
        len(blob) - _HEADER.size
    ) % _ENTRY.size:
        raise AclError(f'an ACL of {len(blob)} bytes')
    (version,) = _HEADER.unpack_from(blob)
    if version != _VERSION:
        raise AclError(f'an ACL of version {version}')
    entries = []
    for offset in range(_HEADER.size, len(blob), _ENTRY.size):
        tag, perm, ident = _ENTRY.unpack_from(blob, offset)
        if tag not in _TAGS or perm & ~0o7:
            raise AclError(f'an ACL entry of tag {tag:#x}, perm {perm:#o}')
        entries.append(Entry(tag=tag, id=ident, perm=perm))
    return tuple(entries)


def encode(entries: tuple[Entry, ...]) -> bytes:
    """
    Write an ACL as its xattr, in the order the kernel requires.

    :param entries: The entries.
    :returns: The attribute's value.
    """
    return _HEADER.pack(_VERSION) + b''.join(
        _ENTRY.pack(e.tag, e.perm, e.id) for e in sorted(entries)
    )


def from_mode(mode: int) -> tuple[Entry, ...]:
    """
    The ACL a file without one has: its mode's three classes.

    :param mode: The file's mode.
    :returns: The owner's, the group's and other's entries.
    """
    return (
        Entry(USER_OBJ, NO_ID, (mode >> 6) & 0o7),
        Entry(GROUP_OBJ, NO_ID, (mode >> 3) & 0o7),
        Entry(OTHER, NO_ID, mode & 0o7),
    )


def granted(
    entries: tuple[Entry, ...], uid: int, perm: int
) -> tuple[Entry, ...] | None:
    """
    *entries*, with *uid* given at least *perm*.

    The mask becomes the union of the entries it limits, as ``setfacl``
    sets it, so the owning group keeps exactly the access its own entry
    gives it, and no other entry gains anything.

    :param entries: The ACL as it is.
    :param uid: The user to give access.
    :param perm: The access, ``rwx`` as the bits 4, 2 and 1.
    :returns: The new entries, or ``None`` when *uid* already has
        *perm* in effect.
    """
    named = [e for e in entries if e.tag == USER and e.id == uid]
    mask = next((e.perm for e in entries if e.tag == MASK), 0o7)
    if named and named[0].perm & perm == perm and mask & perm == perm:
        return None
    kept = [e for e in entries if e not in named and e.tag != MASK]
    want = Entry(USER, uid, perm | (named[0].perm if named else 0))
    kept.append(want)
    union = 0
    for entry in kept:
        if entry.tag in _GROUP_CLASS:
            union |= entry.perm
    kept.append(Entry(MASK, NO_ID, union))
    return tuple(sorted(kept))
