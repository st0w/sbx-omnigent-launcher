"""One reviewer's vote and the report behind it."""

from __future__ import annotations

from typing import ClassVar

from sbx_omnigent.runner.records.saved import Pairs, SavedModel, Strings


class ReviewRecord(SavedModel):
    """
    One reviewer's vote and the report behind it.

    Captured because the reviewer does not survive its own vote: its
    microVM is disposed as soon as the votes are in, and disposing a
    session deletes the transcript with it. Nothing else in the run
    keeps the reasoning — an APPROVED verdict used to be reduced to a
    single token and the report dropped on the spot, which is the
    reasoning behind a decision to SHIP.

    :param chunk: Module id this vote belongs to (``None`` outside a
        campaign), so a module's pull request carries only its own.
    :param stage: The review stage's id.
    :param reviewer: The agent name that voted.
    :param round_no: Which review round this was (1-based).
    :param verdict: ``'APPROVED'``, ``'BLOCKING'``, or ``None`` when the
        reviewer never stated one (treated as blocking).
    :param turns: ``(role, text)`` message pairs, oldest first.

    Read back from run state leniently: a record without a string
    ``stage`` and ``reviewer`` is dropped, and any other malformed value
    restores as its default or as ``RESTORED_AS`` says.
    """

    RESTORED_AS: ClassVar[dict[str, object]] = {
        'chunk': None, 'round_no': 1, 'verdict': None,
    }

    chunk: str | None
    stage: str
    reviewer: str
    round_no: int
    verdict: str | None
    turns: Pairs = ()
    #: The reviewer's NON-BLOCKING findings, lifted from its
    #: ``FINDINGS:`` block. Empty when it raised none, or when it did
    #: not use the marker.
    #:
    #: Kept as the UNION of the three sections below, which it predates
    #: — every existing consumer reads this one, and a resumed run's
    #: state carries it. The sections are what routing reads.
    findings: Strings = ()
    #: The union's three parts, in the reviewer's own words. Additive
    #: with empty defaults, so state written before the split restores
    #: as "uncategorized" rather than refusing to load — which is why
    #: RUN_STATE_VERSION does not move.
    defects: Strings = ()
    later_increment: Strings = ()
    premises: Strings = ()
    #: Checks the sandbox stopped this reviewer running. NOT in
    #: :attr:`findings`, so nothing files, ledgers or verifies them;
    #: they are surfaced once per stage instead (#41). Additive like the
    #: sections above.
    environment: Strings = ()
    #: The writer node this vote was cast against. Two candidates are
    #: reviewed per chunk, so a finding is meaningless without it.
    target: str | None = None
    #: The report behind a BLOCKING verdict, verbatim. Empty for an
    #: approval, whose observations are already sorted into the three
    #: sections above.
    #:
    #: Blocking findings have no marker — a reviewer writes prose under
    #: a heading — so there is nothing to lift into a list. Keeping the
    #: report whole is what lets triage read it later; the alternative
    #: was a new required marker, which is the channel #15 showed to be
    #: lossy. Additive with an empty default, so state written before
    #: it restores as "no report" and RUN_STATE_VERSION does not move.
    blocking_report: str = ''
    #: Files saved under the run directory with this record, committed
    #: beside the reviews record at publish: a security scan's own
    #: report folder. Additive with an empty default, like the above.
    attachments: Strings = ()

    def filed_findings(self) -> list[tuple[int, str]]:
        """
        The findings that belong in the tracker, with their ids' index.

        Everything except ``later_increment``, which is ROUTED to the
        decisions ledger instead: those items are addressed to a module
        that has not been planned yet, and an issue is the wrong shape
        for them — it waits for a human to notice it was meant for
        somebody else.

        The index is the position in :attr:`findings`, NOT in the
        returned list. :func:`finding_id` is positional, so numbering a
        filtered list would shift every id after the first routed item
        and re-file findings already closed. Filtering must never
        renumber.

        :returns: ``(index, text)`` pairs, in :attr:`findings` order.
        """
        routed = set(self.later_increment)
        return [
            (index, text)
            for index, text in enumerate(self.findings, start=1)
            if text not in routed
        ]

    @property
    def label(self) -> str:
        """``"<stage>-<reviewer>"`` — the node label used in logs."""
        return f'{self.stage}-{self.reviewer}'

    @property
    def slug(self) -> str:
        """
        A filename stem unique per reviewer and round.

        No module prefix: in a campaign the runner has already
        namespaced the stage id (``m1-review``), so the label carries
        the module. :attr:`chunk` exists for the pull-request filter,
        not for naming.
        """
        return f'{self.label}-r{self.round_no}'
