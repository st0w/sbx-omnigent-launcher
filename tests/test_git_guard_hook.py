"""The git-write hook as Claude Code runs it.

Claude Code sends a PreToolUse request on standard input and reads a
``deny`` decision from standard output. The installed hook runs under
the system's Python with ``-I``, outside any virtual environment, so
these tests also install it into a scratch folder the way the guide
does and run it there. Run from the repository root.
"""

from __future__ import annotations

import ast
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from sbx_omnigent.git_guard import hook

_ENTRY = Path('deploy/host/block_git_writes.py')
_SETTINGS = Path('deploy/host/managed-settings.json')
_PACKAGE = Path('sbx_omnigent/git_guard')
_INSTALLED = '/etc/claude-code/hooks/block_git_writes.py'


def _request(command: object) -> str:
    return json.dumps(
        {'tool_name': 'Bash', 'tool_input': {'command': command}}
    )


def _answer(stdin: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = hook.main(io.StringIO(stdin), out, err)
    return code, out.getvalue(), err.getvalue()


def _fails(command: str) -> str | None:
    raise RuntimeError(f'broken on {command}')


class TestMain(unittest.TestCase):
    def test_a_write_is_denied(self) -> None:
        code, out, _ = _answer(_request('git push'))
        decision = json.loads(out)['hookSpecificOutput']
        self.assertEqual(
            (code, decision['hookEventName'], decision['permissionDecision']),
            (0, 'PreToolUse', 'deny'),
        )

    def test_the_reason_names_the_invocation(self) -> None:
        _, out, _ = _answer(_request('git push origin x'))
        reason = json.loads(out)['hookSpecificOutput'][
            'permissionDecisionReason'
        ]
        self.assertIn('`git push origin x` changes git state', reason)

    def test_a_read_says_nothing(self) -> None:
        self.assertEqual(_answer(_request('git status')), (0, '', ''))

    def test_a_command_that_is_not_text_says_nothing(self) -> None:
        self.assertEqual(_answer(_request(['git', 'push'])), (0, '', ''))

    def test_unreadable_requests(self) -> None:
        for stdin in ('not json', '{}', '[]', '"x"', '{"tool_input": 1}'):
            with self.subTest(stdin=stdin):
                code, out, err = _answer(stdin)
                self.assertEqual((code, out), (hook.UNREADABLE, ''))
                self.assertIn('unreadable hook input', err)

    def test_it_never_allows(self) -> None:
        self.assertNotIn('"allow"', _answer(_request('git push'))[1])


class TestFindWrite(unittest.TestCase):
    def test_the_parser_decides_when_it_works(self) -> None:
        err = io.StringIO()
        self.assertEqual(hook.find_write('git push', err), 'git push')

    def test_a_failing_parser_falls_back_to_the_pattern(self) -> None:
        err = io.StringIO()
        found = hook.find_write('git push', err, find=_fails)
        self.assertEqual((found, 'broken on' in err.getvalue()),
                         ('git push', True))

    def test_the_pattern_still_allows_a_read(self) -> None:
        found = hook.find_write('git status', io.StringIO(), find=_fails)
        self.assertIsNone(found)

    def test_both_failing_refuses_anything_naming_git(self) -> None:
        err = io.StringIO()
        found = hook.find_write(
            'git status', err, find=_fails, fallback=_fails
        )
        self.assertEqual(
            (found, err.getvalue().count('broken on')),
            (hook.UNPARSED, 2),
        )

    def test_both_failing_allows_a_command_without_git(self) -> None:
        found = hook.find_write(
            'ls -l', io.StringIO(), find=_fails, fallback=_fails
        )
        self.assertIsNone(found)


class TestInstalled(unittest.TestCase):
    """The hook installed as the guide says, run as Claude Code does."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.hooks = Path(tmp.name) / 'hooks'
        package = self.hooks / 'sbx_omnigent' / 'git_guard'
        package.mkdir(parents=True)
        shutil.copy('sbx_omnigent/__init__.py', package.parent)
        for module in _PACKAGE.glob('*.py'):
            shutil.copy(module, package)
        shutil.copy(_ENTRY, self.hooks)

    def run_hook(self, stdin: str) -> subprocess.CompletedProcess[str]:
        # -S as well as -I: no site-packages at all, which proves the
        # hook needs nothing outside the standard library.
        return subprocess.run(
            [sys.executable, '-I', '-S',
             str(self.hooks / _ENTRY.name)],
            input=stdin, capture_output=True, text=True, check=False,
            timeout=60, cwd=self.hooks.parent,
        )

    def test_it_denies_a_write(self) -> None:
        result = self.run_hook(_request('sudo -u x git commit -m y'))
        decision = json.loads(result.stdout)['hookSpecificOutput']
        self.assertEqual(decision['permissionDecision'], 'deny')

    def test_it_allows_a_read_silently(self) -> None:
        result = self.run_hook(_request('git log -1'))
        self.assertEqual((result.returncode, result.stdout), (0, ''))

    def test_it_reports_an_unreadable_request(self) -> None:
        result = self.run_hook('nope')
        self.assertEqual(result.returncode, hook.UNREADABLE)


class TestShape(unittest.TestCase):
    def test_the_package_imports_only_the_standard_library(self) -> None:
        for path in _PACKAGE.glob('*.py'):
            tree = ast.parse(path.read_text(encoding='utf-8'))
            for node in ast.walk(tree):
                names = []
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom) and node.module:
                    names = [node.module]
                for name in names:
                    with self.subTest(path=path.name, name=name):
                        top = name.split('.')[0]
                        self.assertTrue(
                            top in sys.stdlib_module_names
                            or name.startswith('sbx_omnigent.git_guard'),
                        )

    def test_managed_settings_run_it_isolated(self) -> None:
        settings = json.loads(_SETTINGS.read_text(encoding='utf-8'))
        command = settings['hooks']['PreToolUse'][0]['hooks'][0]['command']
        self.assertEqual(command, f'/usr/bin/python3 -I {_INSTALLED}')

    def test_the_entry_script_is_executable(self) -> None:
        self.assertTrue(_ENTRY.stat().st_mode & 0o111)


if __name__ == '__main__':
    unittest.main()
