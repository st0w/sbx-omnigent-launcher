"""The shipped role templates: which exist, and what each one says.

Run: python -m unittest tests.test_pipeline_templates
"""

from __future__ import annotations

import unittest

from sbx_omnigent.pipeline.errors import PipelineError
from sbx_omnigent.pipeline.templates import (
    available_templates,
    template_prompt,
)


class TestTemplates(unittest.TestCase):
    def test_available_includes_core_roles(self) -> None:
        names = set(available_templates())
        for role in ('coder', 'tdd-writer', 'planner', 'judge'):
            self.assertIn(role, names)

    def test_unknown_template_raises(self) -> None:
        with self.assertRaises(PipelineError):
            template_prompt('does-not-exist')

    def test_writers_and_the_bug_reviewer_know_the_code_shape_limits(
        self,
    ) -> None:
        # A long file is hard to read whole, for people and agents, and
        # an agent told nothing writes one: the launcher reached 13,490
        # lines in one module. The project's own limits come first; the
        # defaults apply where it states none.
        for role in ('coder', 'tdd-writer', 'refactoring', 'bug-reviewer'):
            with self.subTest(role=role):
                prompt = ' '.join(template_prompt(role).split())
                self.assertIn('1,000 lines', prompt)
                if role != 'tdd-writer':
                    self.assertIn('complexity 10', prompt)

    def test_the_bug_reviewer_does_not_block_on_code_shape(self) -> None:
        # The project's own checks enforce the limits; a reviewer
        # blocking on them too would loop a writer over a style rule.
        prompt = ' '.join(template_prompt('bug-reviewer').split())
        self.assertIn('non-blocking unless the contract requires it', prompt)

    def test_reviewers_are_told_a_green_suite_is_not_enough(self) -> None:
        """
        Over the gcp-custom-roles-1 campaign: 46 reviewer turns, and
        across its SIX code increments not one blocking finding from
        either reviewer. The only two blocks landed on the DOCS
        increment — where there was no meaningful suite to stand
        behind, so the reviewer had to read, and immediately found
        real defects in both candidates (three missing caveats in one,
        a wrong SHA-256 in the other).

        The suite cannot BE the review: the tests were written from
        the same plan the implementation was, so passing them shows
        the code agrees with the plan, not that either is right.

        Hence a REPORTING requirement rather than "be more critical".
        The latter is unfalsifiable, and a lever asking an agent to
        exercise judgement about how much work to do was already tried
        and reverted. Agents comply readily with "state X in your
        reply" — SELECT, VERDICT, DISPUTED.
        """
        for role in ('security-reviewer', 'bug-reviewer'):
            with self.subTest(role=role):
                prompt = template_prompt(role)
                self.assertIn(
                    'A green suite is necessary, not sufficient', prompt
                )
                # Wrap-agnostic: the clause spans a line break in
                # the template, so match on its two halves.
                self.assertIn('NAME AT LEAST ONE THING YOU', prompt)
                self.assertIn('DOES NOT CHECK', prompt)
                # The escape hatch must stay explicit: a reviewer that
                # found nothing uncovered says so, rather than skipping
                # the requirement or inventing something to report.
                self.assertIn('say that plainly', prompt)

    def test_the_test_author_must_see_the_suite_go_green_once(self) -> None:
        """
        Three builds have now been lost to a suite no implementation
        could pass. The last shipped three such tests: a fixture string
        one test required stored and another forbade, a SQL alias on the
        reserved word `constraint` that cannot parse, and a call to a
        frozen function with the wrong signature.

        The previous lever asked for a per-assertion witness, and it
        missed all three: two were broken test CODE rather than
        unsatisfiable assertions, and the third was a contradiction
        between a PAIR of tests, each satisfiable alone. Per-assertion
        witnesses do not compose into a satisfiable suite. Only running
        the whole suite against something does.

        So the requirement is the green half of red-green, reported:
        build a throwaway stub, see the suite pass once, delete it.
        """
        prompt = template_prompt('tdd-writer')
        flat = ' '.join(prompt.split())

        self.assertIn('PROVE THE SUITE CAN GO GREEN', prompt)
        # Every test, not a sample, and really run -- not reasoned
        # about.
        self.assertIn('must have PASSED at least once', flat)
        self.assertIn('Run the WHOLE suite against it', flat)
        # The stub is the instrument; leaving it behind is the thing the
        # tests-only gate exists to catch, so the deletion is explicit.
        self.assertIn('DELETE the stub', prompt)
        # Both non-green outcomes must stay reachable, or the writer
        # resolves every conflict by weakening a test.
        self.assertIn('DISPUTED', prompt)
        self.assertIn('never weaken a test to reach green', flat.lower())

    def test_the_test_author_may_stub_but_never_commit_one(self) -> None:
        # The prohibition protects the JUDGE: a stub on the branch hands
        # both implementers one design. That is enforced against the
        # committed diff, so it must not be written as a ban on stubs
        # existing -- which is what blocked the green check for three
        # builds.
        prompt = template_prompt('tdd-writer')
        flat = ' '.join(prompt.split())

        self.assertIn('What you COMMIT is test files ONLY', flat)
        self.assertIn('two independent ones the judge exists to compare', flat)
        self.assertNotIn('not in any scratch, temp', flat)

    def test_reviewers_stay_author_blind(self) -> None:
        # The adversarial framing is deliberately author-BLIND, never
        # author-assuming: "treat this as junior work" would tell a
        # reviewer to weight evidence by an inferred property of the
        # author, which is what these lines exist to forbid.
        for role in ('security-reviewer', 'bug-reviewer', 'judge'):
            with self.subTest(role=role):
                # Whitespace-collapsed: the sentence wraps differently
                # in each template.
                prompt = ' '.join(template_prompt(role).split())
                self.assertIn('nothing about them is worth inferring', prompt)


class TestThePlannerTemplate(unittest.TestCase):
    def test_the_planner_template_names_what_the_gate_accepts(self) -> None:
        """The guidance and the matcher must not drift apart.

        The reviewer reads the planner's message in the UI, not the
        runner's terminal, so the template is where the rule actually
        reaches a human. A template naming a phrase the gate refuses
        would strand the pipeline on a message the human was told to
        send.
        """
        prompt = template_prompt('planner')

        self.assertIn('APPROVED', prompt)
        for retired in ('PLAN COMPLETE', 'PLAN APPROVED'):
            with self.subTest(retired=retired):
                self.assertNotIn(retired, prompt)


if __name__ == '__main__':
    unittest.main()
