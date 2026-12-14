"""A file's POSIX access ACL, as the kernel stores it."""

from __future__ import annotations

import struct
import unittest

from sbx_omnigent.sbx_access.posix_acl import (
    GROUP,
    GROUP_OBJ,
    MASK,
    NO_ID,
    OTHER,
    USER,
    USER_OBJ,
    AclError,
    Entry,
    decode,
    encode,
    from_mode,
    granted,
)

_RUNNER = 983


def _blob(*entries: tuple[int, int, int], version: int = 2) -> bytes:
    return struct.pack('<I', version) + b''.join(
        struct.pack('<HHI', *e) for e in entries
    )


class TestTheFormat(unittest.TestCase):
    def test_a_mode_is_its_three_classes(self) -> None:
        self.assertEqual(
            from_mode(0o100640),
            (
                Entry(USER_OBJ, NO_ID, 0o6),
                Entry(GROUP_OBJ, NO_ID, 0o4),
                Entry(OTHER, NO_ID, 0o0),
            ),
        )

    def test_entries_are_written_in_the_kernels_order(self) -> None:
        entries = (
            Entry(OTHER, NO_ID, 0),
            Entry(USER, 7, 6),
            Entry(USER_OBJ, NO_ID, 6),
            Entry(USER, 3, 4),
        )
        self.assertEqual(
            encode(entries),
            _blob(
                (USER_OBJ, 6, NO_ID), (USER, 4, 3), (USER, 6, 7),
                (OTHER, 0, NO_ID),
            ),
        )

    def test_what_is_written_reads_back(self) -> None:
        entries = (*from_mode(0o750), Entry(USER, _RUNNER, 7))
        self.assertEqual(decode(encode(entries)), tuple(sorted(entries)))

    def test_a_malformed_acl_is_refused(self) -> None:
        cases = {
            'empty': b'',
            'torn entry': _blob((USER_OBJ, 6, NO_ID))[:-1],
            'other version': _blob((USER_OBJ, 6, NO_ID), version=1),
            'unknown tag': _blob((0x40, 6, NO_ID)),
            'unknown permission': _blob((USER_OBJ, 0o10, NO_ID)),
        }
        for name, blob in cases.items():
            with self.subTest(name), self.assertRaises(AclError):
                decode(blob)


class TestGranting(unittest.TestCase):
    def test_a_file_without_an_acl_gains_the_user_and_a_mask(self) -> None:
        self.assertEqual(
            granted(from_mode(0o600), _RUNNER, 0o6),
            (
                Entry(USER_OBJ, NO_ID, 0o6),
                Entry(USER, _RUNNER, 0o6),
                Entry(GROUP_OBJ, NO_ID, 0o0),
                Entry(MASK, NO_ID, 0o6),
                Entry(OTHER, NO_ID, 0o0),
            ),
        )

    def test_the_owning_group_keeps_only_its_own_access(self) -> None:
        after = granted(from_mode(0o640), _RUNNER, 0o6)
        assert after is not None
        group = next(e for e in after if e.tag == GROUP_OBJ)
        mask = next(e for e in after if e.tag == MASK)
        self.assertEqual((group.perm, mask.perm), (0o4, 0o6))

    def test_other_entries_are_kept_as_they_are(self) -> None:
        before = (
            *from_mode(0o600), Entry(USER, 5, 0o4), Entry(GROUP, 9, 0o1),
            Entry(MASK, NO_ID, 0o5),
        )
        after = granted(before, _RUNNER, 0o6)
        assert after is not None
        self.assertIn(Entry(USER, 5, 0o4), after)
        self.assertIn(Entry(GROUP, 9, 0o1), after)
        self.assertIn(Entry(MASK, NO_ID, 0o7), after)

    def test_a_users_entry_only_widens(self) -> None:
        before = (
            *from_mode(0o600), Entry(USER, _RUNNER, 0o1),
            Entry(MASK, NO_ID, 0o1),
        )
        after = granted(before, _RUNNER, 0o6)
        assert after is not None
        self.assertIn(Entry(USER, _RUNNER, 0o7), after)
        self.assertEqual(
            [e for e in after if e.tag == USER], [Entry(USER, _RUNNER, 0o7)]
        )

    def test_access_already_in_effect_changes_nothing(self) -> None:
        before = (
            *from_mode(0o600), Entry(USER, _RUNNER, 0o7),
            Entry(MASK, NO_ID, 0o6),
        )
        self.assertIsNone(granted(before, _RUNNER, 0o6))

    def test_access_the_mask_withholds_is_granted(self) -> None:
        before = (
            *from_mode(0o600), Entry(USER, _RUNNER, 0o6),
            Entry(MASK, NO_ID, 0o0),
        )
        after = granted(before, _RUNNER, 0o6)
        assert after is not None
        self.assertIn(Entry(MASK, NO_ID, 0o6), after)


if __name__ == '__main__':
    unittest.main()
