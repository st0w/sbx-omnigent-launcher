"""What a planner's plan must contain, and how to have it written out.

What the plan ends with (a module's decisions for later modules, or the
increments of a flat plan) is asked for in the planner's first turn, so
the plan the human approves already holds it. It used to be asked for
only in a rewrite after the approval, which nobody saw; an approval of
a whole plan now keeps that plan as written, with no rewrite.
"""

from __future__ import annotations

from sbx_omnigent.pipeline import Subtask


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


def plan_ending(module: Subtask | None) -> str:
    """
    What a plan must end with, for the builders and later modules.

    A campaign's per-module planner designs its own module only, because
    the human supplied the module list: its plan ends with a work
    breakdown the test writer turns into the failing suite, and the
    decisions that bind later modules. The up-front planner ends with
    the increments to build.

    :param module: The module being planned in a campaign, or ``None``
        for the up-front planner.
    :returns: The requirement, starting with a blank line.
    """
    if module is not None:
        return (
            '\n\nInclude a concrete work breakdown with '
            'mechanically verifiable done-criteria the test writer '
            'can turn directly into a failing test suite.'
            '\n\nFinally, if this module settled anything that '
            'CONSTRAINS a later module — a contract another module '
            'must consume, a convention, an alternative that was '
            'considered and rejected, an agreement reached with the '
            'human — end with a block headed exactly "DECISIONS FOR '
            'LATER MODULES:" and one "- <decision>" line each, each '
            'written so a planner who was NOT in this conversation '
            'can act on it. Omit the block entirely if this module '
            'settled nothing that binds later work.'
        )
    return (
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
