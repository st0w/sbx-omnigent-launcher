"""What the plan gate tells the human about each version of the plan.

Every version is shown with what changed since the one before it, so
what was approved is what the human can see was kept. A version the
planner wrote after the human's approval is shown before anything
checks it, and it waits for an approval of its own.
"""

from __future__ import annotations

from sbx_omnigent.runner.plan_approval.versions import (
    PlanVersion,
    diff_size,
)

#: How each kind of version came to be, as a notice says it.
_HOW = {
    'approved': 'the text you approved, kept exactly as written',
    'rewritten': "the planner's rewrite you approved",
    'edited': 'the edits you approved, applied exactly',
}


def accepted(
    version: PlanVersion, changes: str, *, new: bool
) -> tuple[str, str]:
    """
    The notice for a version the gate has just accepted.

    :param version: The version.
    :param changes: The diff from the version before it, or ``''``.
    :param new: Whether it is a new version, rather than the newest one
        approved again unchanged.
    :returns: ``(headline, details)``.
    """
    size = f'{len(version.text):,} characters'
    if not new:
        return (
            f'Plan version {version.number}, unchanged',
            f'What you approved is version {version.number} as it '
            f'stands ({size}): nothing in it has changed.',
        )
    how = _HOW[version.source]
    if not changes:
        return (
            f'Plan version {version.number}: {how}',
            f'{size}. This is the first version of the plan.',
        )
    added, removed = diff_size(changes)
    return (
        f'Plan version {version.number}: +{added} / -{removed} lines '
        f'from version {version.number - 1}',
        f'Version {version.number} is {how} ({size}). Every change from '
        f'version {version.number - 1} is below.\n\n{changes}',
    )


def rewrite(
    number: int, text: str, changes: str, *, saved: str
) -> tuple[str, str]:
    """
    The notice for a rewrite that waits for the human's approval.

    :param number: The number it gets once approved.
    :param text: The rewrite.
    :param changes: Its diff from the newest version, or ``''`` when
        there is none yet.
    :param saved: Where it is saved in the run folder.
    :returns: ``(headline, details)``.
    """
    size = f'{len(text):,} characters'
    ask = (
        'Reply APPROVED to accept it as the plan, or ask the planner for '
        'changes first. Nothing checks it until you do.'
    )
    if not changes:
        return (
            f'Your move: approve the plan the planner just wrote '
            f'(version {number})',
            f"The planner's last reply is the whole plan ({size}). It was "
            f'written after your approval, so you have not approved this '
            f'text yet. {ask}\n\nSaved as {saved} in the run folder.',
        )
    added, removed = diff_size(changes)
    return (
        f'Your move: approve the rewrite (version {number}: +{added} / '
        f'-{removed} lines)',
        f'The planner wrote the whole plan out again ({size}). Every '
        f'change from version {number - 1} is below: check that it holds '
        f'only what you agreed, and that nothing was dropped. {ask}'
        f'\n\nSaved as {saved} in the run folder.\n\n{changes}',
    )


def unchanged(latest: PlanVersion) -> tuple[str, str]:
    """
    The notice for a rewrite identical to the newest version.

    :param latest: The newest version.
    :returns: ``(headline, details)``.
    """
    return (
        f"The planner's rewrite is version {latest.number} unchanged: ask "
        f'for the changes, then reply APPROVED',
        f'None of the changes discussed since version {latest.number} '
        f'are in it. Ask the planner to make them, then reply APPROVED.',
    )


def edits_refused(version: PlanVersion, reasons: list[str]) -> tuple[str, str]:
    """
    The notice for approved edits that did not apply.

    :param version: The version they were for.
    :param reasons: Why each refused edit did not apply.
    :returns: ``(headline, details)``.
    """
    listed = '\n'.join(f'- {reason}' for reason in reasons)
    return (
        f'Nothing changed: {len(reasons)} edit(s) did not match version '
        f'{version.number}, and the planner is fixing them',
        f'The edits you approved could not be applied exactly, so version '
        f'{version.number} stands unchanged:\n{listed}\n\nThe planner '
        f'has been told why. Reply APPROVED once it has posted them '
        f'again.',
    )


def disputes_found(count: int) -> tuple[str, str]:
    """
    The notice for a check that found problems.

    :param count: How many.
    :returns: ``(headline, details)``.
    """
    return (
        f'Plan check found {count} problem(s): the planner will propose '
        f'fixes',
        'The report from the check follows, sent to the planner, which '
        'will walk you through each problem and propose each fix as an '
        'exact edit to the plan.',
    )


def your_move_after_disputes() -> tuple[str, str]:
    """
    The notice that approval has reopened after a check's disputes.

    :returns: ``(headline, details)``.
    """
    return (
        'Your move: reply APPROVED to re-check, or APPROVED AS IS to '
        'accept',
        'Settle the problems above with the planner, in normal messages, '
        'until its last message holds every edit you agreed. Then send a '
        'message that is exactly one of:\n\nAPPROVED: those edits are '
        'applied exactly, and the plan is checked again.\n\nAPPROVED AS '
        'IS: the plan is accepted with no further check, with those edits '
        'applied if the last message from the planner holds any.\n\nIf '
        'the last message from the planner is not edits, the planner '
        'writes the plan out in full instead, and you approve that before '
        'it is checked.',
    )
