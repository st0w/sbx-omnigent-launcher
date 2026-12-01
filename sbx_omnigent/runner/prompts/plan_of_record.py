"""The approved plan of record, as reviewers, judge and triage see it.

The writers build from the plan the human approved, and that plan may
depart from the brief: planning is where the human settles what the
brief left open or got wrong. Reviewers, the judge and the verifier
were shown only the brief, so they judged plan-approved departures as
defects. On 2026-11-20 four deviations the owner approved in planning
(frozen into the tests) were each raised as a contract DISPUTE by both
bug reviewers, and the run halted on decisions already made.
"""

from __future__ import annotations

#: For a reviewer: where the plan and the brief differ, the plan wins.
FOR_REVIEW = (
    'THE PLAN GOVERNS WHERE IT DIFFERS FROM THE TASK. A human approved '
    'this plan after the Task was written, so a departure from the Task '
    'that the plan settled is a decision already made, not a defect: do '
    'not block on it, and never DISPUTE it. A dispute is for a '
    'contradiction the plan did not settle, such as a frozen test '
    'against the plan, or two parts of the plan against each other.'
)

#: For the judge: a settled departure is not a fault in a candidate.
FOR_JUDGE = (
    'THE PLAN GOVERNS WHERE IT DIFFERS FROM THE TASK. A human approved '
    'this plan after the Task was written. A candidate that follows the '
    'plan where it departs from the Task has made the decided choice, '
    'not a mistake; judge it that way.'
)

#: For the verifier: a finding against the plan is ``decided``.
FOR_TRIAGE = (
    'A human approved this plan after the brief was written, and where '
    'the two differ the plan governs. A finding that argues against '
    'something this plan settled is `decided`: quote the plan in your '
    'reason, since it is not committed in your mount yet.'
)


def plan_block(plan: str | None, rule: str) -> str:
    """
    The plan of record under a heading, and how to weigh it.

    :param plan: The approved plan, or ``None`` when the run has none
        (no planner, or one that has not run).
    :param rule: How this reader weighs the plan against the brief:
        :data:`FOR_REVIEW`, :data:`FOR_JUDGE` or :data:`FOR_TRIAGE`.
    :returns: The block, or ``''`` when there is no plan.
    """
    if not plan or not plan.strip():
        return ''
    return (
        '\n\n--- The approved plan of record ---\n'
        f'{plan.strip()}\n'
        '--- End of the plan of record ---\n\n'
        f'{rule}'
    )
