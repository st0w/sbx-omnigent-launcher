"""
The sbx service giving a runner access to what its VMs wrote.

sbx writes the files an agent VM changes as the service's user, with
the mode the VM gave them and without the default ACL of the folder
they land in (seen with sbx 0.46, 2026-12-14: 0600, 0640 and 0660,
no ACL). The runner whose run root they are in cannot read them, so
its ``git add`` fails. Only their owner can change that, and the
service runs as their owner, so it gives the runner the access the
run root's default ACL was meant to give: an ACL entry for the
runner's uid, read and write, and passage through folders.

It is the service's user granting access to its own files at another
user's request, so it acts on as little as it can:

- only below the caller's run root, which comes from the service's
  config and never from the request;
- folder by folder from an open handle on that root, never following
  a link, and never into another filesystem;
- only to plain files and folders the service's user owns, and never
  a file with a second hard link, the one way a run root could hold a
  name for a file of that user's from elsewhere;
- for the caller's uid alone. The owning group and others keep what
  they had.
"""

from __future__ import annotations

import errno
import os
import posixpath
import stat
from dataclasses import dataclass

from sbx_omnigent.sbx_access.config import Caller, within
from sbx_omnigent.sbx_access.posix_acl import (
    XATTR,
    AclError,
    decode,
    encode,
    from_mode,
    granted,
)
from sbx_omnigent.sbx_access.protocol import Reply
from sbx_omnigent.sbx_access.tree_protocol import ShareTree

#: How a folder is opened: never through a link.
_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC

#: How a file is opened: a handle on the name itself, never its
#: contents, so a pipe cannot block and a file no one may read still
#: has its ACL set; never through a link.
_NODE = os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC

#: Errors that mean an entry changed while it was being shared: it went
#: away, became a link, or became something else. It is left alone.
_MOVED = frozenset({errno.ENOENT, errno.ELOOP, errno.ENOTDIR})

#: The deepest a shared tree may go.
MAX_DEPTH = 256

#: Read, write and execute or passage, as ACL permission bits.
_RW = 0o6
_RWX = 0o7


class ShareError(Exception):
    """A tree that will not be shared."""


def share_tree(
    request: ShareTree, caller: Caller, *, owner: int | None = None
) -> Reply:
    """
    Give *caller* access to the files the service's user wrote.

    :param request: The tree.
    :param caller: Who asked; its run root bounds the tree.
    :param owner: The uid whose files are shared; ``None`` for this
        process's (tests).
    :returns: How many files and folders gained access, or why none
        could.
    """
    if not within(request.path, caller.run_root):
        return Reply(
            ok=False,
            error=f'{request.path} is not under the run root of '
            f'{caller.user}',
        )
    rel = posixpath.relpath(request.path, caller.run_root)
    parts = () if rel == '.' else tuple(rel.split('/'))
    walk = _Walk(
        uid=caller.uid, owner=os.geteuid() if owner is None else owner
    )
    try:
        top = _open_below(caller.run_root, parts)
        try:
            walk.tree(top, depth=0)
        finally:
            os.close(top)
    except (OSError, AclError, ShareError) as exc:
        return Reply(ok=False, error=f'cannot share {request.path}: {exc}')
    return Reply(ok=True, shared=walk.shared)


def _open_below(root: str, parts: tuple[str, ...]) -> int:
    """
    Open the folder *parts* below *root*, one name at a time.

    :param root: The run root.
    :param parts: The names below it.
    :returns: A handle on the folder.
    :raises OSError: If a name is missing, a link, or not a folder.
    """
    fd = os.open(root, _DIR)
    try:
        for part in parts:
            child = os.open(part, _DIR, dir_fd=fd)
            os.close(fd)
            fd = child
    except BaseException:
        os.close(fd)
        raise
    return fd


@dataclass
class _Walk:
    """
    One share, folder by folder.

    :param uid: Who is given access.
    :param owner: Whose files are shared.
    :param shared: How many gained access so far.
    """

    uid: int
    owner: int
    shared: int = 0

    def tree(self, fd: int, *, depth: int) -> None:
        """
        Share the folder *fd* and everything below it.

        :param fd: A handle on the folder.
        :param depth: How far below the requested tree it is.
        :raises ShareError: If the tree is deeper than
            :data:`MAX_DEPTH`.
        :raises OSError: If a folder cannot be listed, or an ACL set.
        """
        if depth > MAX_DEPTH:
            raise ShareError(f'it is more than {MAX_DEPTH} folders deep')
        here = os.fstat(fd)
        if here.st_uid == self.owner:
            self._grant(fd, here.st_mode, _RWX)
        with os.scandir(fd) as listing:
            entries = [
                (e.name, e.stat(follow_symlinks=False)) for e in listing
            ]
        for name, seen in entries:
            if stat.S_ISDIR(seen.st_mode):
                self._folder(fd, name, here.st_dev, depth)
            elif stat.S_ISREG(seen.st_mode) and self._ours(seen):
                self._file(fd, name, seen)

    def _folder(self, parent: int, name: str, dev: int, depth: int) -> None:
        """
        Share a folder below *parent*, on the same filesystem.

        One the service's user may not read holds nothing it wrote,
        since writing there would need that access too.

        :param parent: A handle on the folder holding it.
        :param name: Its name.
        :param dev: The filesystem of the requested tree.
        :param depth: How far below the requested tree *parent* is.
        """
        try:
            fd = os.open(name, _DIR, dir_fd=parent)
        except OSError as exc:
            if exc.errno in _MOVED or exc.errno == errno.EACCES:
                return
            raise
        try:
            if os.fstat(fd).st_dev == dev:
                self.tree(fd, depth=depth + 1)
        finally:
            os.close(fd)

    def _file(self, parent: int, name: str, seen: os.stat_result) -> None:
        """
        Share a file below *parent*, if it is still the one listed.

        :param parent: A handle on the folder holding it.
        :param name: Its name.
        :param seen: What the listing found there.
        """
        try:
            fd = os.open(name, _NODE, dir_fd=parent)
        except OSError as exc:
            if exc.errno in _MOVED:
                return
            raise
        try:
            now = os.fstat(fd)
            same = (now.st_dev, now.st_ino) == (seen.st_dev, seen.st_ino)
            if same and stat.S_ISREG(now.st_mode) and self._ours(now):
                perm = _RWX if now.st_mode & 0o111 else _RW
                # A handle opened with O_PATH has no xattr calls of its
                # own; its /proc name reaches the same file, not a link.
                self._grant(f'/proc/self/fd/{fd}', now.st_mode, perm)
        finally:
            os.close(fd)

    def _ours(self, seen: os.stat_result) -> bool:
        """
        Whether a file is the service user's, and has no other name.

        :param seen: Its status.
        :returns: Whether it may be shared.
        """
        return seen.st_uid == self.owner and seen.st_nlink == 1

    def _grant(self, target: int | str, mode: int, perm: int) -> None:
        """
        Give :attr:`uid` *perm* on *target*, unless it has it.

        :param target: A handle on a folder, or a file's /proc name.
        :param mode: Its mode, for an ACL it does not have yet.
        :param perm: The access.
        :raises OSError: If its ACL cannot be read or set.
        :raises AclError: If its ACL is not one this reads.
        """
        try:
            entries = decode(os.getxattr(target, XATTR))
        except OSError as exc:
            if exc.errno != errno.ENODATA:
                raise
            entries = from_mode(mode)
        wanted = granted(entries, self.uid, perm)
        if wanted is None:
            return
        os.setxattr(target, XATTR, encode(wanted))
        self.shared += 1
