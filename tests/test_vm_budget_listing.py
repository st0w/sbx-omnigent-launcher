"""Which sandboxes sbx lists, for pruning ended leases."""

from __future__ import annotations

import subprocess
import unittest
from collections.abc import Callable

from sbx_omnigent.vm_budget import ledger as ledger_mod
from sbx_omnigent.vm_budget.record import BudgetError


class TestListedSandboxes(unittest.TestCase):
    def _run(self, **result: object) -> Callable[..., object]:
        def run(argv: list[str], **_kwargs: object) -> object:
            self.assertEqual(argv, ['sbx', 'ls', '-q'])
            return subprocess.CompletedProcess(
                argv, result.get('rc', 0), result.get('out', ''),
                result.get('err', ''),
            )
        return run

    def test_one_name_per_line(self) -> None:
        self.assertEqual(
            ledger_mod.listed_sandboxes(self._run(out='a\n  b \n\n')),
            frozenset({'a', 'b'}),
        )

    def test_a_failed_listing_is_refused(self) -> None:
        with self.assertRaises(BudgetError) as caught:
            ledger_mod.listed_sandboxes(self._run(rc=1, err='not signed in'))
        self.assertIn('not signed in', str(caught.exception))

    def test_sbx_that_cannot_run_is_refused(self) -> None:
        def run(argv: list[str], **_kwargs: object) -> object:
            raise OSError('no sbx')

        with self.assertRaises(BudgetError):
            ledger_mod.listed_sandboxes(run)

    def test_sbx_that_hangs_is_refused(self) -> None:
        def run(argv: list[str], **_kwargs: object) -> object:
            raise subprocess.TimeoutExpired(argv, 20)

        with self.assertRaises(BudgetError):
            ledger_mod.listed_sandboxes(run)


if __name__ == '__main__':
    unittest.main()
