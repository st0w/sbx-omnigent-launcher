"""The names of the VMs the sbx service makes."""

from __future__ import annotations

import unittest

from sbx_omnigent.sbx_access import names


class TestBoxName(unittest.TestCase):
    def test_it_is_prefixed_short_and_unique(self) -> None:
        a = names.box_name('egress-check', 'x' * 200)
        b = names.box_name('egress-check', 'x' * 200)
        self.assertTrue(a.startswith('egress-check-xxx'))
        self.assertLessEqual(len(a), names.NAME_MAX)
        self.assertNotEqual(a, b)

    def test_it_is_a_safe_sandbox_name(self) -> None:
        name = names.box_name('egress-check', 'Run / with $pace')
        self.assertRegex(name, r'^egress-check-run-with-pace-[0-9a-f]{6}$')

    def test_a_project_always_survives_the_cut(self) -> None:
        project = 'p' * 32
        name = names.box_name('egress-check', project, 'r' * 200)
        self.assertTrue(names.is_callers(name, 'egress-check', project))


class TestIsCallers(unittest.TestCase):
    def test_a_name_the_caller_built(self) -> None:
        name = names.box_name('egress-check', 'alpha', 'run-1')
        self.assertTrue(names.is_callers(name, 'egress-check', 'alpha'))

    def test_another_projects_name(self) -> None:
        name = names.box_name('egress-check', 'beta', 'run-1')
        self.assertFalse(names.is_callers(name, 'egress-check', 'alpha'))

    def test_another_kind(self) -> None:
        name = names.box_name('verify', 'alpha', 'run-1')
        self.assertFalse(names.is_callers(name, 'egress-check', 'alpha'))

    def test_the_prefix_alone(self) -> None:
        self.assertFalse(
            names.is_callers('egress-check-alpha-', 'egress-check', 'alpha')
        )

    def test_a_name_too_long(self) -> None:
        name = 'egress-check-alpha-' + 'a' * 40
        self.assertFalse(names.is_callers(name, 'egress-check', 'alpha'))

    def test_characters_sbx_would_read_otherwise(self) -> None:
        for rest in ('a_b', 'A', 'a b', 'a/b', 'a.b', 'a\nb'):
            with self.subTest(rest=rest):
                self.assertFalse(names.is_callers(
                    f'egress-check-alpha-{rest}', 'egress-check', 'alpha'
                ))


if __name__ == '__main__':
    unittest.main()
