"""The sbx service giving a runner access to what its VMs wrote."""

from __future__ import annotations

import errno
import os
import shutil
import tempfile
import unittest

import click
from pydantic import ValidationError

from sbx_omnigent.sbx_access.access import DirectAccess
from sbx_omnigent.sbx_access.calls import Sbx
from sbx_omnigent.sbx_access.client import ServiceAccess
from sbx_omnigent.sbx_access.config import Caller
from sbx_omnigent.sbx_access.posix_acl import (
    GROUP_OBJ,
    MASK,
    USER,
    XATTR,
    Entry,
    decode,
)
from sbx_omnigent.sbx_access.protocol import AnyRequest, Reply, read_request
from sbx_omnigent.sbx_access.tree_client import ShareRefused, share_through
from sbx_omnigent.sbx_access.tree_protocol import ShareTree
from sbx_omnigent.sbx_access.tree_share import share_tree
from tests.support.sbx_service import serve_in_thread
from tests.support.sbx_vms import FakeVms

#: The runner's uid: any number names a user in an ACL.
_RUNNER = 65534


def _acl(path: str) -> tuple[Entry, ...]:
    """:returns: *path*'s access ACL; ``()`` when it has none."""
    try:
        return decode(os.getxattr(path, XATTR, follow_symlinks=False))
    except OSError as exc:
        if exc.errno == errno.ENODATA:
            return ()
        raise


def _runners(path: str) -> int | None:
    """:returns: The runner's access in effect on *path*, if any."""
    acl = _acl(path)
    named = [e.perm for e in acl if e.tag == USER and e.id == _RUNNER]
    mask = [e.perm for e in acl if e.tag == MASK]
    return named[0] & mask[0] if named and mask else None


def _write(path: str, mode: int) -> str:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as out:
        out.write('x\n')
    os.chmod(path, mode)
    return path


class TestTheRequest(unittest.TestCase):
    def test_a_plain_absolute_path_is_taken(self) -> None:
        self.assertEqual(
            read_request(b'{"call": "share-tree", "path": "/r/a-1/b.c_d"}'),
            ShareTree(call='share-tree', path='/r/a-1/b.c_d'),
        )

    def test_any_other_path_is_refused(self) -> None:
        for path in (
            '', '/', 'r/a', '/r/../etc', '/r/./a', '/r//a', '/r/a/',
            '/r/a b', '/r/$HOME', '/r/a\n', '/' + 'a' * 4096,
        ):
            with self.subTest(path=path), self.assertRaises(
                ValidationError
            ):
                ShareTree(call='share-tree', path=path)


class TestSharing(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix='sbx-share-')
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = os.path.join(self.tmp, 'runs')
        self.tree = os.path.join(self.root, 'runs', 'app', 'r1', 'nodes', 'b')
        os.makedirs(self.tree)
        self.caller = Caller('run-app', _RUNNER, 'app', self.root)

    def share(self, path: str, *, owner: int | None = None) -> Reply:
        return share_tree(
            ShareTree(call='share-tree', path=path), self.caller, owner=owner
        )

    def test_files_the_vm_wrote_become_the_runners(self) -> None:
        plain = _write(os.path.join(self.tree, 'src', 'a.rs'), 0o600)
        tool = _write(os.path.join(self.tree, 'run.sh'), 0o750)
        reply = self.share(self.tree)
        self.assertTrue(reply.ok, reply.error)
        self.assertEqual(_runners(plain), 0o6)
        self.assertEqual(_runners(tool), 0o7)
        self.assertEqual(_runners(os.path.join(self.tree, 'src')), 0o7)

    def test_the_owning_group_and_others_gain_nothing(self) -> None:
        path = _write(os.path.join(self.tree, 'a.rs'), 0o640)
        self.share(self.tree)
        self.assertEqual(os.stat(path).st_mode & 0o7, 0)
        group = [e.perm for e in _acl(path) if e.tag == GROUP_OBJ]
        self.assertEqual(group, [0o4])

    def test_it_says_how_many_and_a_second_share_changes_nothing(self):
        _write(os.path.join(self.tree, 'a.rs'), 0o600)
        _write(os.path.join(self.tree, 'b.rs'), 0o600)
        first = self.share(self.tree)
        self.assertGreaterEqual(first.shared or 0, 2)
        self.assertEqual(self.share(self.tree).shared, 0)

    def test_the_whole_run_root_may_be_shared(self) -> None:
        path = _write(os.path.join(self.tree, 'a.rs'), 0o600)
        self.assertTrue(self.share(self.root).ok)
        self.assertEqual(_runners(path), 0o6)

    def test_files_another_user_owns_are_left_alone(self) -> None:
        path = _write(os.path.join(self.tree, 'a.rs'), 0o600)
        reply = self.share(self.tree, owner=os.geteuid() + 1)
        self.assertEqual((reply.ok, reply.shared), (True, 0))
        self.assertEqual(_acl(path), ())

    def test_a_link_inside_the_tree_is_never_followed(self) -> None:
        outside = _write(os.path.join(self.tmp, 'secret', 'auth.json'), 0o600)
        os.symlink(outside, os.path.join(self.tree, 'auth.json'))
        os.symlink(
            os.path.dirname(outside), os.path.join(self.tree, 'secrets')
        )
        self.assertTrue(self.share(self.tree).ok)
        self.assertEqual(_acl(outside), ())
        self.assertEqual(_acl(os.path.dirname(outside)), ())

    def test_a_link_on_the_way_to_the_tree_is_refused(self) -> None:
        outside = _write(os.path.join(self.tmp, 'secret', 'auth.json'), 0o600)
        os.symlink(
            os.path.dirname(outside), os.path.join(self.root, 'away')
        )
        reply = self.share(os.path.join(self.root, 'away'))
        self.assertFalse(reply.ok)
        self.assertEqual(_acl(outside), ())

    def test_a_file_with_a_second_name_is_left_alone(self) -> None:
        outside = _write(os.path.join(self.tmp, 'secret', 'auth.json'), 0o600)
        inside = os.path.join(self.tree, 'auth.json')
        os.link(outside, inside)
        self.assertTrue(self.share(self.tree).ok)
        self.assertEqual(_acl(outside), ())

    def test_a_path_outside_the_run_root_is_refused(self) -> None:
        outside = _write(os.path.join(self.tmp, 'secret', 'auth.json'), 0o600)
        for path in (os.path.dirname(outside), self.root + '-other'):
            with self.subTest(path=path):
                reply = self.share(path)
                self.assertFalse(reply.ok)
                self.assertIn('not under the run root of run-app', reply.error)
        self.assertEqual(_acl(outside), ())

    def test_a_missing_tree_is_refused(self) -> None:
        reply = self.share(os.path.join(self.root, 'gone'))
        self.assertFalse(reply.ok)
        self.assertIn('cannot share', reply.error or '')

    def test_a_tree_too_deep_is_refused(self) -> None:
        deep = os.path.join(self.tree, *(['d'] * 260))
        os.makedirs(deep)
        reply = self.share(self.tree)
        self.assertFalse(reply.ok)
        self.assertIn('folders deep', reply.error or '')


class _Service:
    def __init__(self, reply: Reply) -> None:
        self.reply = reply
        self.asked: list[AnyRequest] = []

    def __call__(
        self, request: AnyRequest, timeout_s: float
    ) -> tuple[Reply, int]:
        self.asked.append(request)
        return self.reply, 0


class TestTheRunnersSide(unittest.TestCase):
    def test_it_asks_for_the_tree(self) -> None:
        service = _Service(Reply(ok=True, shared=3))
        share_through(service, '/srv/runs/app/r1')
        self.assertEqual(
            service.asked,
            [ShareTree(call='share-tree', path='/srv/runs/app/r1')],
        )

    def test_a_refusal_stops_the_runner(self) -> None:
        service = _Service(Reply(ok=False, error='not under the run root'))
        with self.assertRaises(ShareRefused) as caught:
            share_through(service, '/srv/runs/app/r1')
        self.assertIn('not under the run root', str(caught.exception))

    def test_a_path_the_service_would_refuse_is_never_sent(self) -> None:
        service = _Service(Reply(ok=True, shared=0))
        with self.assertRaises(ShareRefused):
            share_through(service, 'relative/path')
        self.assertEqual(service.asked, [])

    def test_a_runner_of_the_servers_user_shares_nothing(self) -> None:
        DirectAccess('/nonexistent').share_tree('/nonexistent/tree')


class TestThroughTheService(unittest.TestCase):
    def test_the_runner_gets_its_tree_and_the_service_logs_it(self) -> None:
        tmp = tempfile.mkdtemp(prefix='sbx-share-')
        self.addCleanup(shutil.rmtree, tmp, True)
        root = os.path.join(tmp, 'runs')
        path = _write(os.path.join(root, 'r1', 'a.rs'), 0o600)
        me = Caller('run-test', os.geteuid(), 'alpha', root)
        said: list[str] = []
        sock = os.path.join(tmp, 'sbx.sock')
        serve_in_thread(
            self, sock, {me.uid: me},
            sbx=Sbx(vms=FakeVms().vms(None)), say=said.append,
        )
        ServiceAccess(sock).share_tree(os.path.join(root, 'r1'))
        self.assertTrue(any(e.tag == MASK for e in _acl(path)))
        self.assertIn(
            f'[sbx-service] run-test share-tree {root}/r1: ok, 2 shared',
            said,
        )

    def test_a_refusal_reaches_the_runner(self) -> None:
        tmp = tempfile.mkdtemp(prefix='sbx-share-')
        self.addCleanup(shutil.rmtree, tmp, True)
        me = Caller('run-test', os.geteuid(), 'alpha', tmp + '/runs')
        sock = os.path.join(tmp, 'sbx.sock')
        serve_in_thread(
            self, sock, {me.uid: me},
            sbx=Sbx(vms=FakeVms().vms(None)), say=lambda _line: None,
        )
        with self.assertRaises(click.ClickException) as caught:
            ServiceAccess(sock).share_tree(tmp)
        self.assertIn('not under the run root', str(caught.exception))


if __name__ == '__main__':
    unittest.main()
