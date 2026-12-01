"""The verifier's turn: the findings and blocking reports to check."""

from __future__ import annotations

from sbx_omnigent.runner.prompts.plan_of_record import FOR_TRIAGE, plan_block
from sbx_omnigent.runner.records.reviews import ReviewRecord


def findings_block(
    pending: list[tuple[ReviewRecord, int, str]]
) -> str:
    """
    The numbered non-blocking findings and their answer format.

    :param pending: ``(record, index, text)`` in presentation order.
    :returns: One section of the verifier's turn.
    """
    listing = '\n'.join(
        f'{position}. [raised by {rec.reviewer} in round '
        f'{rec.round_no} against {rec.target or "this module"}] '
        f'{text}'
        for position, (rec, _index, text) in enumerate(
            pending, start=1
        )
    )
    return (
        'Your mount is the code that is about to ship. Below are the '
        "NON-BLOCKING findings this module's reviewers raised "
        'alongside their approvals. Nobody has acted on them, and '
        'each one that reaches the tracker costs a human a triage.\n\n'
        'Check each against the code IN YOUR MOUNT and say what you '
        'found. Read the file. Run something if it settles it. A '
        "conclusion you reached by reasoning about the finding's own "
        'wording, without opening the code, is worth nothing here — '
        'that is exactly the triage you are supposed to save.\n\n'
        f'{listing}\n\n'
        'End your reply with a `DISPOSITIONS:` block, one line per '
        'finding, `- <number>: <verdict> — <what you checked>`, '
        'using one of these verdicts:\n\n'
        '`reproduces` — it is real and present in this code.\n'
        '`absent` — it is not true of this code. Say what you looked '
        'at. A finding raised against an earlier round, or against '
        'the candidate that lost, often lands here.\n'
        '`recorded` — real, but the codebase already documents it '
        'deliberately: a docstring, a plan of record, a named test. '
        'CITE THE PLACE, file and line. Not "this is known" — where.\n'
        '`decided` — it argues against a decision already recorded '
        'in the repository. Cite that decision.\n'
        '`duplicate` — the same defect as another number in this '
        'list, or as a blocking claim below. Name which first: '
        '`duplicate — of 3` or `duplicate — of B1.2`.\n\n'
        'Only `reproduces` is filed. The other four are recorded '
        'with your reason and read by a human later, so the reason '
        'IS the deliverable: a withheld finding is one nobody will '
        'look at again, and your sentence is all that stands behind '
        'that. When you cannot tell, say `reproduces` — a wasted '
        'triage is cheap and a lost defect is not. Omit a number '
        'entirely and it is filed, which is the same safe outcome.'
    )


def blocking_block(
    reports: list[tuple[ReviewRecord, str]]
) -> str:
    """
    The blocking reports and the per-claim answer format.

    :param reports: ``(record, report)`` in presentation order.
    :returns: One section of the verifier's turn.
    """
    listing = '\n\n'.join(
        f'Report {position} — `{rec.reviewer}` blocked '
        f'`{rec.target or "this module"}` in round {rec.round_no}:\n\n'
        f'{text.strip()}'
        for position, (rec, text) in enumerate(reports, start=1)
    )
    return (
        'Separately: these reviewers BLOCKED a candidate in this '
        'module. Each report was relayed to the writer it blocked, '
        'and that writer usually fixed it — but its COMPETITOR was '
        'never told, and the judge may well have selected the '
        'competitor. So every claim below is an open question '
        'about the code in your mount, whichever branch it was '
        'first raised against.\n\n'
        f'{listing}\n\n'
        'Read each report, and for every distinct DEFECT the '
        'reviewer blocked on, add one line to a '
        '`BLOCKING-DISPOSITIONS:` block at the end of your reply:\n\n'
        '`- B<report>.<claim>: <verdict> — <the defect in one '
        'sentence>, and what you checked`\n\n'
        'A report also says what its reviewer checked and found '
        'sound: a test suite or linter that passed, an audit that '
        'came back clean, files left unchanged, changes it '
        'approved. That is its EVIDENCE, not a claim. Never number '
        'it: a sound result checked again is still true, and would '
        'be filed as a defect that shipped. Number only what the '
        'reviewer says is WRONG.\n\n'
        'Number the claims yourself, in the order the report makes '
        'them: `B1.1`, `B1.2`, then `B2.1`. Judge each against THE '
        'CODE IN YOUR MOUNT: `reproduces` (present in this code), '
        '`absent` (not true of this code; say what you looked at), '
        '`recorded` (the codebase documents it deliberately; cite '
        'file and line), `decided` (it argues against a decision '
        'recorded in the repository; cite it) or `duplicate`.\n\n'
        'A blocking claim keeps its severity. Here `duplicate` means '
        'the same defect as another BLOCKING claim, named first: '
        '`duplicate — of B1.2`. When it is the same defect as a '
        'non-blocking finding above, answer it here as if that '
        'finding did not exist (`reproduces` if it is present), and '
        'mark the finding `duplicate — of B<report>.<claim>`.\n\n'
        'Only `reproduces` is filed, and the sentence you write '
        'becomes the issue somebody reads — so state the defect '
        'itself, with the file and line, rather than pointing back '
        'at the report. `absent` is the ordinary outcome for a '
        'claim the writer fixed, and saying so costs nothing. A '
        'claim you say nothing about is NOT filed, so a report you '
        'skip is a defect nobody sees again.'
    )


def verify_instruction(
    pending: list[tuple[ReviewRecord, int, str]],
    reports: list[tuple[ReviewRecord, str]] | None = None,
    plan: str | None = None,
) -> str:
    """
    Ask for a conclusion on each raised finding, against the tree.

    The findings are NUMBERED here and answered by number. A verifier
    echoing `topology/impl-a/bugs/r4#3` back correctly is a
    transcription task with a silent failure mode — a mistyped id
    re-files the finding it was meant to close.

    Blocking reports are asked about in the same turn, under their
    own header. They arrive as prose rather than a list, so the
    verifier enumerates the claims itself instead of a reviewer
    hitting a marker exactly.

    :param pending: ``(record, index, text)`` in presentation order.
    :param reports: ``(record, report)`` for each BLOCKING vote.
    :param plan: The approved plan of record, or ``None``. A finding
        against what it settled is ``decided``.
    :returns: The turn's instruction.
    """
    parts: list[str] = []
    if block := plan_block(plan, FOR_TRIAGE):
        parts.append(block.lstrip())
    if pending:
        parts.append(findings_block(pending))
    if reports:
        parts.append(blocking_block(reports))
    return '\n\n'.join(parts)
