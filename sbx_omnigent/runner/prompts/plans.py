"""What a planner's plan must contain, and how to have it written out.

What the plan ends with (a module's decisions for later modules, or the
increments of a flat plan) is asked for in the planner's first turn, so
the plan the human approves already holds it. It used to be asked for
only in a rewrite after the approval, which nobody saw; an approval of
a whole plan now keeps that plan as written, with no rewrite.
"""

from __future__ import annotations

from sbx_omnigent.pipeline.model import Subtask


def consolidation_instruction(module: Subtask | None) -> str:
    """
    Ask the planner to write the whole plan out after an approval.

    Driven only when the human approved a message that is not the whole
    plan, such as a list of changes. The rewrite is shown to the human,
    who approves it before anything checks it. It ends as the plan
    always must: see :func:`plan_ending`.

    :param module: The module being planned in a campaign, or ``None``
        for the up-front planner.
    :returns: The turn text.
    """
    base = (
        'The plan is APPROVED. Output the COMPLETE, consolidated final '
        'design plan now as a single self-contained Markdown document '
        'that folds in every decision from our discussion. No '
        'questions, no "reply APPROVED", no conversational framing — '
        'this document is saved as the plan of record and handed to '
        'the builders. Still prose/design only: do NOT write code or '
        'files.\n\nCarry every artifact you produced earlier in this '
        'session forward VERBATIM: diagrams (mermaid included), '
        'schema and DDL blocks, table definitions, interface '
        'signatures, worked examples. This document is committed to '
        'the repository as the design record and must stand alone — '
        'a reader who never saw this conversation gets only what is '
        'in it. Consolidating means folding in the decisions we '
        'reached, NOT summarizing away detail: a shorter document '
        'that dropped a diagram is a worse one.'
    )
    if module is not None:
        return base + (
            f'\n\nScope: this is module [{module.id}] — {module.title}. '
            'Design ONLY this module, treating the artifacts from '
            'prior modules already in your worktree as frozen, fixed '
            'contracts.'
        ) + plan_ending(module)
    return base + plan_ending(None)


#: What a plan says its pull request must state (see
#: :mod:`sbx_omnigent.runner.parsing.pr_text`). Asked for here, not in
#: the planner template: a Claude agent's template goes on its launch
#: command line, which the planner's already fills.
_PR_TEXT_ASK = (
    '\n\nIf the brief says what the pull request must state, add a '
    'section headed "Pull request text" (a section number before it is '
    'fine). It is copied into the pull request word for word, so write '
    'the statements themselves, as facts: which existing tests change '
    'and why, or that none does; what the live run must confirm; '
    'anything the change relies on but does not declare; and any case '
    "left for a follow-up. Do not restate the brief's rule (such as "
    '"the pull request names each changed test"): a pull request that '
    'repeats the rule tells its reviewer nothing. Leave the section out '
    'when the brief asks nothing of the pull request.'
)

#: How a flat plan splits that text between its increments' PRs.
_PR_TEXT_PER_INCREMENT = (
    ' When there are several increments, give each its own subsection '
    'under it, with its id in brackets in the heading, such as '
    '"[core]": each increment\'s pull request carries only its own.'
)


def plan_ending(module: Subtask | None) -> str:
    """
    What a plan must end with, for the builders and later modules.

    A campaign's per-module planner designs its own module only, because
    the human supplied the module list: its plan ends with a work
    breakdown the test writer turns into the failing suite, and the
    decisions that bind later modules. The up-front planner ends with
    the increments to build. Both are asked first for what the pull
    request must state, so that section never follows those blocks.

    :param module: The module being planned in a campaign, or ``None``
        for the up-front planner.
    :returns: The requirement, starting with a blank line.
    """
    if module is not None:
        return (
            '\n\nInclude a concrete work breakdown with '
            'mechanically verifiable done-criteria the test writer '
            'can turn directly into a failing test suite.'
            + _PR_TEXT_ASK
            + '\n\nFinally, if this module settled anything that '
            'CONSTRAINS a later module — a contract another module '
            'must consume, a convention, an alternative that was '
            'considered and rejected, an agreement reached with the '
            'human — end with a block headed exactly "DECISIONS FOR '
            'LATER MODULES:" and one "- <decision>" line each, each '
            'written so a planner who was NOT in this conversation '
            'can act on it. Omit the block entirely if this module '
            'settled nothing that binds later work.'
        )
    return _PR_TEXT_ASK + _PR_TEXT_PER_INCREMENT + (
        '\n\nThen, as the FINAL section, output an ordered '
        'implementation plan under a line reading exactly '
        '"SUBTASKS:" — one line per independently-buildable increment, '
        'each formatted "- [<short-id>] <one-line goal>" (e.g. '
        '"- [core] contracts and core skeleton"). Order them by '
        'DEPENDENCY — whatever later increments build on comes first — '
        'and the builders implement them one at a time in sequence.'
        '\n\nSize them deliberately, and err LARGE. Every increment '
        'pays a full build-and-review cycle: a microVM for every '
        'writer, reviewer and judge in it, each booting and installing '
        'a toolchain before it does any work of its own, and some of '
        'them compiling the project from clean. That cost is fixed '
        'per increment and identical whether the increment changes '
        'seven lines or seven hundred. So '
        'choose the LARGEST increment that can still be reviewed '
        'properly in one pass, not the smallest that can be separated: '
        'three increments that are one feature in three parts should '
        'usually be one. Split only for a reason you can name — an '
        'artifact that must be frozen before its consumer is written, a '
        'genuinely independent surface, or an increment so large that '
        'one review could not do it justice. If the work is genuinely a '
        'single increment, list exactly one.'
        # Layer 1 of the tests-only gate. A tests stage that cannot
        # write its suite against the existing public surface has
        # nowhere to go at RUN time: in a compiled language a test
        # naming a type that does not exist fails to build rather
        # than fails, taking every other test with it. Asked here so
        # the human meets it at the approval gate they already sit
        # through, instead of a campaign stopping at 3am. Measured:
        # across this project's history every greenfield module
        # needed new surface and every incremental chunk needed
        # none, so the answer is usually one word.
        '\n\nFor EACH increment, add a second line reading '
        '`SURFACE: none` or `SURFACE: <what must exist first>`. It '
        "answers one question: can that increment's tests be "
        'written against the public API that already exists when it '
        'starts? Adding a new crate, module or public type that '
        'nothing exposes yet means the answer is NOT none — name it. '
        'Everything else — new behaviour behind an existing '
        'interface, a new provider method on a trait that is already '
        'there, anything testable by observing calls and results — '
        'is `SURFACE: none`, which is the common case. This is not a '
        'request to design the API; it is a flag so a human can '
        'decide up front rather than a build stopping halfway.'
    )


#: How a planner writes a change to a version of the plan. The runner
#: applies the edits exactly, so every passage they do not touch stays
#: as it was (see :mod:`sbx_omnigent.runner.plan_approval.edits`).
EDIT_FORMAT = (
    'WRITE EACH CHANGE AS AN EXACT EDIT. The runner applies your edits '
    'to the plan exactly as written, and keeps every passage they do '
    'not touch byte for byte. Two kinds, each on lines of its own:\n\n'
    '~~~~\n'
    '<<<<<<< FIND\n'
    'the exact passage, copied from the plan as it stands\n'
    '=======\n'
    'what replaces it (leave it empty to delete the passage)\n'
    '>>>>>>> REPLACE\n'
    '~~~~\n\n'
    '~~~~\n'
    '<<<<<<< SECTION\n'
    '## 4. Storage\n'
    '=======\n'
    '## 4. Storage\n'
    'the whole new section, heading included\n'
    '>>>>>>> REPLACE\n'
    '~~~~\n\n'
    'A FIND passage must occur exactly once in the plan: copy it '
    'character for character, with enough of the text around it to '
    'make it unique. A SECTION names one heading line exactly, and '
    'replaces everything up to the next heading of the same or a higher '
    'level. Wrap each edit in a ~~~~ fence as shown, so it displays as '
    'written. An edit that does not match is refused and comes back to '
    'you; the runner never guesses what you meant. Do not write the '
    'whole plan out again: that rewrites every passage, and a passage '
    'can change or drop out without anyone noticing.'
)


def dispute_instruction(
    count: int, reports: str, version: int, plan: str
) -> str:
    """
    Hand a plan check's disputes to the planner, with the version.

    The version is in the turn because the planner may never have seen
    it whole: a version made by applying edits exists only in the
    runner until now.

    :param count: How many problems the check found.
    :param reports: The checks' reports.
    :param version: The number of the version that was checked.
    :param plan: That version's text.
    :returns: The turn text.
    """
    return (
        f'From the pipeline, not the human: a read-only check of version '
        f'{version} of the plan, which the human approved, found {count} '
        f'problem(s): a claim about the existing code that the repository '
        f'contradicts, or two sections that contradict each other. It ran '
        f'commands against the repository; its reports are below.'
        f'\n\n{reports}\n\nWalk the human through each problem and '
        f'propose what you would change, and wait for them. When you '
        f'have agreed the changes, post all of them together in one '
        f'message, as edits to version {version}, and invite the human '
        f'to reply APPROVED: the runner applies exactly those edits and '
        f'checks the result again. If they reply APPROVED AS IS instead, '
        f'the plan is accepted as it stands, with no further check.'
        f'\n\n{EDIT_FORMAT}'
        f'\n\n--- Version {version} of the plan, as it stands ---\n'
        f'{plan}\n--- End of version {version} ---'
    )


def edits_refused_instruction(version: int, reasons: list[str]) -> str:
    """
    Send refused edits back to the planner.

    :param version: The version the edits were for.
    :param reasons: Why each refused edit did not apply.
    :returns: The turn text.
    """
    listed = '\n'.join(f'- {reason}' for reason in reasons)
    return (
        f'From the pipeline, not the human: the human approved your edits, '
        f'but they could not be applied to version {version} of the plan, '
        f'so nothing was changed:\n{listed}\n\nPost every agreed edit '
        f'again in one message, each matching version {version} exactly, '
        f'and invite the human to reply APPROVED. The plan is in the '
        f"pipeline's earlier message, between the lines that mark "
        f'version {version}.\n\n{EDIT_FORMAT}'
    )


def github_changes_instruction(asked: str, version: int, plan: str) -> str:
    """
    Hand the changes the human asked on GitHub to the planner.

    Only the approver's own request reaches here (see
    :mod:`~sbx_omnigent.runner.plan_approval.github_review`).

    :param asked: What they wrote with the request, or ``''``.
    :param version: The number of the version they reviewed.
    :param plan: That version's text.
    :returns: The turn text.
    """
    said = asked.strip() or (
        '(They wrote nothing with it: ask them what to change.)'
    )
    return (
        f'From the pipeline: the human reviewed version {version} of the '
        f'plan on GitHub and requested changes. What they wrote there:'
        f'\n\n{said}\n\nWalk them through what you would change, and '
        f'wait for them. When you have agreed the changes, post all of '
        f'them together in one message, as edits to version {version}, '
        f'and invite them to reply APPROVED: the runner applies exactly '
        f'those edits, checks the result as before, and puts the changed '
        f'plan on GitHub for a new approval.'
        f'\n\n{EDIT_FORMAT}'
        f'\n\n--- Version {version} of the plan, as it stands ---\n'
        f'{plan}\n--- End of version {version} ---'
    )
