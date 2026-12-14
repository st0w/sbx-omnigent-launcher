"""Finding a git write anywhere in a Bash command line.

The agent writes whole command lines: pipelines, lists, subshells,
``sudo``, ``sh -c`` and heredocs. Each case here pins where git counts
as a command and where it is only text. Run from the repository root.
"""

from __future__ import annotations

import unittest

from sbx_omnigent.git_guard.finder import (
    MAX_DEPTH,
    first_git_write,
    first_git_write_by_pattern,
)
from sbx_omnigent.git_guard.shell_words import (
    is_redirection,
    prepare,
    strip_heredoc_bodies,
    tokenize,
    words_until_operator,
)


class TestCommandPositions(unittest.TestCase):
    def assert_found(self, command: str, invocation: str) -> None:
        self.assertEqual(first_git_write(command), invocation)

    def assert_allowed(self, *commands: str) -> None:
        for command in commands:
            with self.subTest(command=command):
                self.assertIsNone(first_git_write(command))

    def test_names_the_invocation(self) -> None:
        self.assert_found('git commit -m "a b"', 'git commit -m a b')

    def test_after_every_separator(self) -> None:
        for command in (
            'true; git push', 'true && git push', 'false || git push',
            'echo | git push', 'sleep 1 & git push', 'true\ngit push',
            '(git push)', 'echo $(git push)', 'echo `git push`',
            '{ git push; }',
        ):
            with self.subTest(command=command):
                self.assertEqual(first_git_write(command), 'git push')

    def test_after_keywords(self) -> None:
        for command in (
            'if true; then git push; fi', 'while x; do git push; done',
            'if x; then :; else git push; fi', '! git push',
            'if git push; then :; fi', 'until git push; do :; done',
        ):
            with self.subTest(command=command):
                self.assertEqual(first_git_write(command), 'git push')

    def test_after_runners_and_their_options(self) -> None:
        for command in (
            'sudo -u someone git push', 'sudo -- git push',
            'env A=1 -u B git push', 'A=1 B=2 git push',
            'timeout -s KILL 5m git push', 'nice -n 5 git push',
            'nohup git push', 'time git push', 'command git push',
            'exec git push', 'xargs -I {} git push', 'stdbuf -oL git push',
            'sudo -u a env X=1 timeout 5 git push', '/usr/bin/git push',
            'ionice -c3 git push', 'builtin git push', 'watch -n 1 git push',
        ):
            with self.subTest(command=command):
                self.assertEqual(first_git_write(command), 'git push')

    def test_after_find_exec(self) -> None:
        self.assert_found(
            'find . -name x -exec git rm {} ;', 'git rm {}'
        )

    def test_a_runner_value_flag_takes_its_value(self) -> None:
        self.assert_allowed('sudo -u git status')

    def test_as_an_argument_git_is_not_a_command(self) -> None:
        self.assert_allowed(
            'echo git push', 'grep "git push" f', 'man git',
            'ls git', 'cat .git/config', 'gitk', 'echo "x; git push"',
        )

    def test_reads_are_allowed(self) -> None:
        self.assert_allowed(
            'git status && git log -1 | head', 'git diff; git show',
            'cd /path/to && git branch --show-current 2>/dev/null',
            'git fetch && git pull --ff-only',
        )

    def test_the_first_write_is_named(self) -> None:
        self.assert_found('git status; git add x; git push', 'git add x')


class TestRedirections(unittest.TestCase):
    def test_a_redirection_is_not_an_argument(self) -> None:
        self.assertIsNone(first_git_write('git branch >out 2>&1'))

    def test_a_spaced_number_is_an_argument(self) -> None:
        self.assertEqual(first_git_write('git branch 2 > out'), 'git branch 2')

    def test_an_fd_number_is_dropped(self) -> None:
        self.assertEqual(prepare('x 2>&1'), 'x >&1')

    def test_a_redirection_target_is_not_a_command(self) -> None:
        self.assertIsNone(first_git_write('echo hi > git'))

    def test_a_redirection_before_the_command(self) -> None:
        self.assertEqual(first_git_write('>log git push'), 'git push')

    def test_redirection_operators(self) -> None:
        self.assertEqual(
            [is_redirection(t) for t in ('>', '>>', '<', '>&', '&&', '|')],
            [True, True, True, True, False, False],
        )

    def test_words_stop_at_a_control_operator(self) -> None:
        tokens = tokenize('git a > f b && c')
        self.assertEqual(words_until_operator(tokens, 1), ['a', 'b'])

    def test_an_operator_after_a_redirection_still_ends(self) -> None:
        tokens = tokenize('git a > ; b')
        self.assertEqual(words_until_operator(tokens, 1), ['a'])


class TestNestedScripts(unittest.TestCase):
    def test_shell_c_scripts(self) -> None:
        for command in (
            'sh -c "git push"', "bash -lc 'cd x && git push'",
            'zsh -ec "git push"', 'sudo -u a bash -c "git push"',
            '/bin/sh -c "git push"',
        ):
            with self.subTest(command=command):
                self.assertEqual(first_git_write(command), 'git push')

    def test_a_shell_without_c_is_not_read(self) -> None:
        self.assertIsNone(first_git_write('bash script.sh git push'))

    def test_a_dangling_c_is_not_read(self) -> None:
        self.assertIsNone(first_git_write('bash -c'))

    def test_a_double_dash_option_is_not_c(self) -> None:
        self.assertIsNone(first_git_write('bash --norc "git push"'))

    def test_eval(self) -> None:
        self.assertEqual(first_git_write('eval git push'), 'git push')

    def test_nesting_stops_past_the_limit(self) -> None:
        inner = 'git push'
        for _ in range(MAX_DEPTH + 1):
            inner = 'eval ' + inner
        self.assertIsNone(first_git_write(inner))

    def test_nesting_up_to_the_limit_is_read(self) -> None:
        inner = 'git push'
        for _ in range(MAX_DEPTH):
            inner = 'eval ' + inner
        self.assertEqual(first_git_write(inner), 'git push')


class TestHeredocs(unittest.TestCase):
    def test_a_body_is_data(self) -> None:
        command = 'cat > msg <<EOF\ngit stash\nEOF\ngit status'
        self.assertIsNone(first_git_write(command))

    def test_the_command_after_a_body_is_read(self) -> None:
        command = "cat <<'EOF'\nx\nEOF\ngit push"
        self.assertEqual(first_git_write(command), 'git push')

    def test_a_tab_stripped_body(self) -> None:
        command = 'cat <<-EOF\n\tgit stash\n\tEOF\ngit push'
        self.assertEqual(first_git_write(command), 'git push')

    def test_a_tab_indented_end_needs_the_dash(self) -> None:
        command = 'cat <<EOF\n\tEOF\ngit push\nEOF'
        self.assertEqual(strip_heredoc_bodies(command), 'cat <<EOF')

    def test_without_its_terminator_a_marker_is_not_a_heredoc(
        self,
    ) -> None:
        command = 'echo "a << b"\ngit push'
        self.assertEqual(first_git_write(command), 'git push')

    def test_a_here_string_is_not_a_heredoc(self) -> None:
        command = 'cat <<<EOF\ngit push\nEOF'
        self.assertEqual(first_git_write(command), 'git push')

    def test_two_heredocs_on_one_line(self) -> None:
        command = 'x <<A <<B\ngit a\nA\ngit b\nB\ngit push'
        self.assertEqual(first_git_write(command), 'git push')


class TestUnbalancedQuotes(unittest.TestCase):
    def test_falls_back_to_the_pattern(self) -> None:
        self.assertEqual(first_git_write('git push "oops'), 'git push "oops')

    def test_the_pattern_allows_reads(self) -> None:
        self.assertIsNone(first_git_write('git status "oops'))

    def test_the_pattern_finds_git_after_a_separator(self) -> None:
        for text in ('x;git push', 'x|git push', '(git push', '`git push'):
            with self.subTest(text=text):
                self.assertEqual(
                    first_git_write_by_pattern(text), 'git push'
                )

    def test_the_pattern_stops_at_a_separator(self) -> None:
        self.assertEqual(
            first_git_write_by_pattern('git push; ls'), 'git push'
        )

    def test_the_pattern_ignores_git_inside_a_word(self) -> None:
        self.assertIsNone(first_git_write_by_pattern('legit push'))

    def test_the_pattern_accepts_a_path(self) -> None:
        self.assertEqual(
            first_git_write_by_pattern('/usr/bin/git push'), 'git push'
        )


if __name__ == '__main__':
    unittest.main()
