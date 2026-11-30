"""The decisions ledger: what earlier modules settled for later ones."""

from __future__ import annotations

import re

from sbx_omnigent.runner.parsing.text import (
    _DECISION_ITEM_RE,
    _lift_marked_items,
)

#: A per-module planner's cross-module decisions (see
#: :func:`parse_decisions`): a line reading ``DECISIONS FOR LATER
#: MODULES:`` followed by ``- <decision>`` items. Heading/emphasis
#: marks around it are tolerated — models routinely wrap a requested
#: header in ``##`` or ``**``, and losing the whole block to a stray
#: asterisk would silently drop the decisions it names.
_DECISIONS_HEADER_RE = re.compile(
    r'^[ \t]*#{0,6}[ \t]*\*{0,2}[ \t]*'
    r'DECISIONS FOR LATER MODULES[ \t]*:?[ \t]*\*{0,2}[ \t]*$',
    re.MULTILINE | re.IGNORECASE,
)

#: A decisions-ledger module heading: ``## [m1] Ingestion core``.
#:
#: Anchored on ``## [`` so it cannot match the referrals section's
#: ``## Raised in [m1] ...`` subheads. Those are recorded as explicitly
#: NOT binding, and reading them back as decisions would promote a
#: reviewer's passing note into a constraint no later module may alter.
_LEDGER_MODULE_RE = re.compile(r'^##[ \t]+\[([^\]]+)\]', re.M)

#: The top-level heading the referrals section opens with: ``# Raised by
#: review, for a later module``. Everything from it on is NOT binding.
_REFERRALS_DIVIDER_RE = re.compile(r'^#[ \t]+Raised by review\b', re.M)

#: Any second-level heading, a module's or one a person wrote.
_SUBHEAD_RE = re.compile(r'##[ \t]')

#: A referrals subhead: ``## Raised in [m1] Ingestion core``.
_LEDGER_RAISED_RE = re.compile(r'^##[ \t]+Raised in[ \t]+\[([^\]]+)\]', re.M)


def split_at_referrals(text: str) -> tuple[str, str]:
    """
    Split a ledger into its decisions and its referrals.

    :param text: The committed ledger.
    :returns: ``(decisions, referrals)``: everything before the
        ``# Raised by review`` heading, and the heading onward. The
        second is ``''`` when the ledger has no referrals section.
    """
    divider = _REFERRALS_DIVIDER_RE.search(text)
    if divider is None:
        return text, ''
    return text[: divider.start()], text[divider.start():]


def parse_decisions_doc(text: str | None) -> list[tuple[str, str]]:
    """
    Read a committed decisions ledger back into ``(module, text)``.

    The inverse of :meth:`DecisionLedger.document`, and the reason the
    ledger can survive a run at all: its decisions are otherwise
    populated only from run state, so a campaign that builds ONE module
    per run starts empty every time and carries nothing forward.

    Stops at the second top-level heading. Everything after it is the
    referrals section, which the writer marks as not binding — see
    :data:`_LEDGER_MODULE_RE`.

    An item is a bullet or numbered line, the same forms
    :func:`parse_decisions` accepts. Continuation lines are NOT joined
    on, and that is deliberate rather than incidental: the ledger is
    human-edited, and an indented note beneath an item — the annotation
    the file exists to hold — would otherwise be swallowed into the
    decision above it.

    :param text: The committed ledger, or ``None`` when none exists.
    :returns: ``(module id, decision)`` pairs in document order. Empty
        for a missing or heading-less document, which is the normal
        first-module case rather than a failure.
    """
    if not text:
        return []
    body = text
    headings = [
        m.start() for m in re.finditer(r'^#[ \t]', body, re.M)
    ]
    if len(headings) > 1:
        body = body[: headings[1]]
    out: list[tuple[str, str]] = []
    module: str | None = None
    for line in body.splitlines():
        heading = _LEDGER_MODULE_RE.match(line)
        if heading is not None:
            module = heading.group(1).strip()
            continue
        if module is None:
            continue
        item = _DECISION_ITEM_RE.match(line)
        if item is not None:
            value = item.group('text').strip()
            if value:
                out.append((module, value))
    return out


def parse_referrals_doc(text: str | None) -> list[tuple[str, str]]:
    """
    Read a committed ledger's referrals back into ``(module, text)``.

    The partner of :func:`parse_decisions_doc`. Without it a project
    that builds one module per run showed each planner only the
    referrals its own run had raised, and the earlier modules' were
    lost from the committed file at every publish.

    An item belongs to the ``## Raised in [<id>]`` subhead above it.
    Any other ``##`` heading ends that module's items, so a section a
    person added by hand is not read as one module's referrals.

    :param text: The committed ledger, or ``None`` when none exists.
    :returns: ``(module id, referral)`` pairs in document order. Empty
        when the ledger has no referrals section.
    """
    if not text:
        return []
    _decisions, body = split_at_referrals(text)
    out: list[tuple[str, str]] = []
    module: str | None = None
    for line in body.splitlines():
        if _SUBHEAD_RE.match(line):
            heading = _LEDGER_RAISED_RE.match(line)
            module = heading.group(1).strip() if heading else None
            continue
        item = _DECISION_ITEM_RE.match(line)
        if module is None or item is None:
            continue
        value = item.group('text').strip()
        if value:
            out.append((module, value))
    return out


def parse_decisions(text: str | None) -> list[str]:
    """
    Parse a planner's ``DECISIONS FOR LATER MODULES:`` block.

    Each module is planned in its own session, so a decision reached
    with the human while designing module N is invisible to module N+1's
    planner unless it is carried forward deliberately. The per-module
    consolidation turn asks for the decisions that BIND later modules
    under that header; this lifts them out so the runner can thread them
    into every later planner and commit them as one reviewable ledger.

    The LAST such header wins; blank lines inside the list are
    tolerated; the first non-blank line that is not an item ends the
    block. A missing/empty block yields ``[]`` — a module that settled
    nothing cross-cutting is the normal case, not a failure.

    :param text: The module's consolidated plan of record.
    :returns: The decisions, in order, or ``[]`` when none are declared.
    """
    return list(_lift_marked_items(text, _DECISIONS_HEADER_RE))
