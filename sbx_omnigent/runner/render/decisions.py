"""The decisions ledger document: written once, then only added to.

The ledger is committed onto every published module, and people edit
it: they add rulings, correct a referral, annotate a decision. So a
publish inserts the sections it is missing and leaves every byte
already there as it was, like the findings ledger
(:func:`render_findings_ledger`).

Rebuilding it from the run's memory instead lost content at four
publishes, on 2026-09-21, 09-22, 09-23 and 11-30. A run reads back
only what it can parse, so each rebuild dropped hand-written sections
and paragraphs, flattened nested lists, cut module titles not in the
current campaign, and dropped every earlier module's referrals.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from sbx_omnigent.runner.parsing.decisions import (
    _LEDGER_MODULE_RE,
    _LEDGER_RAISED_RE,
    split_at_referrals,
)

#: Under the ledger's title: what a decision is, and how to change one.
_DECISIONS_INTRO = (
    "Recorded by each module's approved plan as BINDING on the "
    'modules that follow. A later module designs against these; '
    'a genuine need to change one is a halt-and-escalate to the '
    'human, never a silent edit.'
)

#: The heading that opens the referrals section, and what follows it.
_REFERRALS_HEAD = (
    '# Raised by review, for a later module\n'
    '\n'
    'A reviewer noticed these and said they belong to a '
    'module that had not been planned yet, so they are '
    'routed here rather than filed as issues addressed to '
    'nobody. They are NOT binding, unlike everything above: '
    'the module that owns one decides what to do about it, '
    'and deciding it is wrong is a legitimate outcome.\n'
)

#: ``(module id, [item, …])``, in the order the modules recorded them.
Entries = Sequence[tuple[str, Sequence[str]]]


def ledger_header(name: str) -> str:
    """
    The start of a new ledger, before any module has a section.

    :param name: The pipeline's name.
    :returns: The title and what a decision is.
    """
    return f'# Decisions carried forward — {name}\n\n{_DECISIONS_INTRO}\n'


def add_sections(
    text: str,
    *,
    decisions: Entries,
    referrals: Entries,
    titles: Mapping[str, str],
) -> str:
    """
    Add each module's missing sections to a ledger.

    A module's decisions go just before the ``# Raised by review``
    heading, or at the end when there is none. Its referrals go at the
    end, and the first referral adds that heading. A module whose
    section is already there gets nothing, so publishing the same
    module again, as a resume after a failed push does, changes
    nothing.

    :param text: The ledger as committed, or :func:`ledger_header` for
        a new one.
    :param decisions: Each module's decisions.
    :param referrals: Each module's referrals.
    :param titles: Module titles by id. A module without one gets a
        bare ``## [<id>]`` heading.
    :returns: *text* with the missing sections inserted, or *text*
        itself when none are missing.
    """
    head, tail = split_at_referrals(text)
    decided = {m.group(1).strip() for m in _LEDGER_MODULE_RE.finditer(head)}
    raised = {m.group(1).strip() for m in _LEDGER_RAISED_RE.finditer(tail)}
    new_head = head
    for module_id, items in decisions:
        if module_id not in decided:
            heading = f'## [{module_id}] {titles.get(module_id, "")}'
            new_head = _append(new_head, _section(heading, items))
    fresh = [(m, items) for m, items in referrals if m not in raised]
    new_tail = tail or (_REFERRALS_HEAD if fresh else '')
    for module_id, items in fresh:
        heading = f'## Raised in [{module_id}] {titles.get(module_id, "")}'
        new_tail = _append(new_tail, _section(heading, items))
    if new_head == head and new_tail == tail:
        return text
    if tail and new_head == head:
        return head + new_tail
    return _append(new_head, new_tail) if new_tail else new_head


def _section(heading: str, items: Sequence[str]) -> str:
    """
    One module's section: its heading, a blank line, then its items.

    :param heading: The heading, title included.
    :param items: The section's bullets.
    :returns: The section, ending in a newline.
    """
    bullets = ''.join(f'- {item}\n' for item in items)
    return f'{heading.rstrip()}\n\n{bullets}'


def _append(before: str, section: str) -> str:
    """
    Put *section* after *before*, a blank line between them.

    Only whitespace is added, and only what the blank line needs, so
    nothing already in *before* changes.

    :param before: The text so far.
    :param section: What goes after it.
    :returns: The two joined.
    """
    if before and not before.endswith('\n'):
        before += '\n'
    if before and not before.endswith('\n\n'):
        before += '\n'
    return before + section
