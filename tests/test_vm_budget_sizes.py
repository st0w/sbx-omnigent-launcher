"""Memory sizes in sbx's notation, the host's memory, sbx's default."""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest

from sbx_omnigent.vm_budget import sizes
from sbx_omnigent.vm_budget.sizes import GIB, MIB


class TestParse(unittest.TestCase):
    def test_each_unit_is_binary(self) -> None:
        cases = {
            '2048k': 2 * MIB,
            '512m': 512 * MIB,
            '6g': 6 * GIB,
            '1t': 1024 * GIB,
        }
        for text, size in cases.items():
            with self.subTest(text=text):
                self.assertEqual(sizes.parse(text), size)

    def test_units_ignore_case_and_spaces_around(self) -> None:
        self.assertEqual(sizes.parse(' 8G '), 8 * GIB)

    def test_what_sbx_notation_does_not_say_is_refused(self) -> None:
        for text in ('6', '6gb', '1.5g', '-1g', 'g', '', 'six g', '6 g'):
            with self.subTest(text=text):
                with self.assertRaises(ValueError):
                    sizes.parse(text)

    def test_zero_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            sizes.parse('0g')


class TestHostMemory(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix='meminfo-')
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.path = os.path.join(self.tmp, 'meminfo')

    def _write(self, text: str) -> None:
        with open(self.path, 'w', encoding='ascii') as fh:
            fh.write(text)

    def test_mem_total_in_bytes(self) -> None:
        self._write('MemTotal:       63384468 kB\nMemFree: 1 kB\n')
        self.assertEqual(sizes.host_memory(self.path), 63384468 * 1024)

    def test_no_mem_total_is_refused(self) -> None:
        self._write('MemFree: 1 kB\n')
        with self.assertRaises(ValueError):
            sizes.host_memory(self.path)

    def test_this_host_reports_some(self) -> None:
        self.assertGreater(sizes.host_memory(), 0)


class TestSbxDefault(unittest.TestCase):
    def test_half_the_host(self) -> None:
        self.assertEqual(sizes.sbx_default(16 * GIB), 8 * GIB)

    def test_never_below_512_mib(self) -> None:
        self.assertEqual(sizes.sbx_default(600 * MIB), 512 * MIB)

    def test_never_above_32_gib(self) -> None:
        self.assertEqual(sizes.sbx_default(256 * GIB), 32 * GIB)


class TestCharge(unittest.TestCase):
    def test_a_vm_with_memory_is_charged_it(self) -> None:
        self.assertEqual(sizes.charge('6g', 64 * GIB), 6 * GIB)

    def test_a_vm_without_is_charged_sbx_default(self) -> None:
        self.assertEqual(sizes.charge(None, 64 * GIB), 32 * GIB)

    def test_a_size_it_cannot_read_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            sizes.charge('lots', 64 * GIB)

    def test_gib_for_a_log_line(self) -> None:
        self.assertEqual(sizes.gib(6 * GIB), '6.0 GiB')


if __name__ == '__main__':
    unittest.main()
