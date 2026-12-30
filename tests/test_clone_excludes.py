"""What a node clone's exclude list keeps out of a writer's branch.

Run: python -m unittest tests.test_clone_excludes
"""

from __future__ import annotations

import contextlib
import io
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from sbx_omnigent.clone_excludes import (
    LEFTOVER_WRITE_EXCLUDE,
    leftover_line,
    leftover_writes,
)
from sbx_omnigent.worktrees import WorktreeManager

#: What a save-then-rename leaves when it is cut off between the two,
#: as seen live: ``key_status_number_bounds_test.rs.tmp.342.*``.
_LEFTOVER = 'bounds_test.rs.tmp.342.1766275050123'


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ['git', '-C', str(cwd), *args],
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def _run(cmd: list[str]) -> str:
    return subprocess.run(
        cmd, capture_output=True, text=True, check=True
    ).stdout


class _Clone(unittest.TestCase):
    def setUp(self) -> None:
        tmp = Path(tempfile.mkdtemp(prefix='wt-left-'))
        self.addCleanup(shutil.rmtree, tmp, True)
        src = tmp / 'src'
        src.mkdir()
        subprocess.run(
            ['git', 'init', '-b', 'main', str(src)],
            check=True, capture_output=True,
        )
        _git(src, 'config', 'user.email', 't@t')
        _git(src, 'config', 'user.name', 't')
        (src / 'README.md').write_text('base\n', encoding='utf-8')
        _git(src, 'add', '-A')
        _git(src, 'commit', '-m', 'init')
        self.mgr = WorktreeManager(
            canonical_root=str(tmp / 'canon'),
            worktree_root=str(tmp / 'wt'),
            default_branch='main',
        )
        self.mgr.create_run('run1', str(src))
        self.wt = Path(self.mgr.create_node_worktree('run1', 'build'))
        self.said = io.StringIO()

    def write(self, rel: str, text: str = 'x\n') -> None:
        path = self.wt / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')

    def commit(self) -> bool:
        with contextlib.redirect_stdout(self.said):
            return self.mgr.commit_node('run1', 'build', message='m')

    def tracked(self) -> list[str]:
        return _git(self.wt, 'ls-files').split()

    def exclude_lines(self) -> list[str]:
        text = (self.wt / '.git' / 'info' / 'exclude').read_text(
            encoding='utf-8'
        )
        return text.split()


class TestALeftoverIsHeldBack(_Clone):
    def test_a_real_change_beside_it_is_committed(self) -> None:
        self.write('bounds_test.rs')
        self.write(_LEFTOVER)
        self.assertTrue(self.commit())
        self.assertIn('bounds_test.rs', self.tracked())

    def test_the_leftover_is_not_committed(self) -> None:
        self.write('bounds_test.rs')
        self.write(_LEFTOVER)
        self.commit()
        self.assertNotIn(_LEFTOVER, self.tracked())

    def test_one_in_a_subfolder_is_held_back_too(self) -> None:
        self.write(f'src/keys/{_LEFTOVER}')
        self.write('src/keys/real.rs')
        self.commit()
        self.assertNotIn(f'src/keys/{_LEFTOVER}', self.tracked())

    def test_it_stays_in_the_worktree(self) -> None:
        self.write(_LEFTOVER)
        self.commit()
        self.assertTrue((self.wt / _LEFTOVER).is_file())


class TestALeftoverAlone(_Clone):
    def test_the_clone_is_not_dirty(self) -> None:
        self.write(_LEFTOVER)
        self.assertFalse(self.mgr.node_is_dirty('run1', 'build'))

    def test_nothing_is_committed(self) -> None:
        self.write(_LEFTOVER)
        self.assertFalse(self.commit())


class TestTheLog(_Clone):
    def test_a_commit_names_each_file_held_back(self) -> None:
        self.write(_LEFTOVER)
        self.write(f'src/{_LEFTOVER}')
        self.commit()
        lines = self.said.getvalue().splitlines()
        self.assertEqual(
            [line for line in lines if 'left out' in line],
            [leftover_line('build', _LEFTOVER),
             leftover_line('build', f'src/{_LEFTOVER}')],
        )

    def test_the_line_names_the_file_the_write_was_for(self) -> None:
        self.assertEqual(
            leftover_line('k1-impl-a', f'src/{_LEFTOVER}'),
            f'[commit] k1-impl-a: left out src/{_LEFTOVER}: a write '
            f'that never finished; src/bounds_test.rs may lack that '
            f'change.',
        )

    def test_a_commit_without_one_says_nothing_of_it(self) -> None:
        self.write('real.rs')
        self.commit()
        self.assertNotIn('left out', self.said.getvalue())


class TestOnlyTheLeftoverShape(_Clone):
    def test_names_without_a_digit_after_tmp_are_committed(self) -> None:
        for name in ('foo.tmp', 'notes.tmp.txt', 'a.tmp.x1'):
            self.write(name)
        self.commit()
        self.assertTrue(
            {'foo.tmp', 'notes.tmp.txt', 'a.tmp.x1'} <= set(self.tracked())
        )

    def test_a_tracked_file_of_that_shape_is_still_committed(self) -> None:
        # An exclude list never hides a file git already tracks.
        self.write(_LEFTOVER, 'one\n')
        _git(self.wt, 'add', '-f', _LEFTOVER)
        _git(self.wt, '-c', 'user.name=t', '-c', 'user.email=t@t',
             'commit', '-qm', 'tracked')
        self.write(_LEFTOVER, 'two\n')
        self.assertTrue(self.commit())
        self.assertEqual(
            _git(self.wt, 'show', f'HEAD:{_LEFTOVER}'), 'two\n'
        )


class TestTheExcludeList(_Clone):
    def test_a_new_clone_has_the_pattern(self) -> None:
        self.assertIn(LEFTOVER_WRITE_EXCLUDE, self.exclude_lines())

    def test_a_clone_made_before_it_gets_it_on_its_commit(self) -> None:
        exclude = self.wt / '.git' / 'info' / 'exclude'
        exclude.write_text('', encoding='utf-8')
        self.write(_LEFTOVER)
        self.assertFalse(self.commit())
        self.assertIn(LEFTOVER_WRITE_EXCLUDE, self.exclude_lines())

    def test_the_pattern_is_written_once(self) -> None:
        self.write('a.rs')
        self.commit()
        self.write('b.rs')
        self.commit()
        self.assertEqual(
            self.exclude_lines().count(LEFTOVER_WRITE_EXCLUDE), 1
        )


class TestListingLeftovers(_Clone):
    def test_they_are_listed_in_order(self) -> None:
        self.write(f'z/{_LEFTOVER}')
        self.write(_LEFTOVER)
        self.assertEqual(
            leftover_writes(_run, str(self.wt)),
            [_LEFTOVER, f'z/{_LEFTOVER}'],
        )

    def test_none_is_an_empty_list(self) -> None:
        self.write('real.rs')
        self.assertEqual(leftover_writes(_run, str(self.wt)), [])


if __name__ == '__main__':
    unittest.main()
