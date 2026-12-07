"""
Read the prompts a session is blocked on, and choose each one's answer.

An agent inside a microVM opens a prompt (an elicitation) when its
harness wants permission for a tool. The VM is the containment
boundary, so the runner answers permission prompts with a yes rather
than lose the turn (see ``SwarmSessionClient._approve_pending``).

A question is different. Claude's AskUserQuestion reaches the runner
as a permission prompt for that tool, with the questions attached. A
bare yes carries no answers, so Omnigent lets the tool run and Claude
Code falls back to its own picker in the VM's terminal, where nobody
can see it: the turn hangs until it times out. That stopped the
planner of a live run on 2026-12-01. So a question is declined with a
note, which Claude receives as the reason, and it asks again in a
normal message the human answers in the session. Omnigent does the
same when its web UI cannot show a question.

A question answered through the prompt would prove nothing about who
answered it anyway: anyone with edit access to the session can resolve
one. What a human alone decides is the plan, through its approval.

The payload shape is the server's, so every reader here is defensive:
a malformed entry is skipped, never fatal to the rest.
"""

from __future__ import annotations

from dataclasses import dataclass

#: Session-snapshot key holding the prompts a session is waiting on.
PENDING_KEY = 'pending_elicitations'

#: Verdicts the resolve endpoint accepts.
ACTIONS = ('accept', 'decline', 'cancel')

#: The tool whose prompt is a question for a human, not a permission.
_QUESTION_TOOL = 'AskUserQuestion'

#: What a declined question tells the agent. Omnigent hands a decline's
#: ``feedback`` to Claude as the reason the tool was refused.
ASK_IN_TEXT = (
    'Nobody can answer a question picker in this run. Ask the same '
    'question, with its options, in a normal message, then end your '
    'turn and wait for the reply.'
)

#: Most characters of prompt text reported.
_TEXT_LIMIT = 600


@dataclass(frozen=True)
class Verdict:
    """
    The answer the runner sends to one pending prompt.

    :param elicitation_id: The prompt's correlation id.
    :param action: One of :data:`ACTIONS`.
    :param content: The payload sent with the action, if any.
    """

    elicitation_id: str
    action: str
    content: dict[str, object] | None = None


def text(pending: object) -> str:
    """
    Best-effort readable text of the prompts a session is waiting on.

    Reads the likely fields and falls back to the raw entry rather than
    lose the question: an unparsed prompt is still far more use to a
    human than a bare timeout.

    :param pending: The snapshot's :data:`PENDING_KEY` value.
    :returns: A one-line summary, or ``''`` when there is nothing.
    """
    if not isinstance(pending, list) or not pending:
        return ''
    out: list[str] = []
    for item in pending[:3]:
        if isinstance(item, dict):
            out.append(_entry_text(item))
        else:
            out.append(str(item))
    return ' | '.join(out)[:_TEXT_LIMIT]


def _entry_text(item: dict[object, object]) -> str:
    """
    The first usable text field of one pending entry.

    :param item: One entry of the pending list.
    :returns: Its text, or its repr when no field has any.
    """
    for key in ('message', 'question', 'prompt', 'text', 'title'):
        value = item.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return repr(item)


def verdicts(pending: object) -> tuple[Verdict, ...]:
    """
    The answer for each prompt a session is waiting on.

    A question is declined with :data:`ASK_IN_TEXT`; every other prompt
    is accepted. Entries without a usable id are skipped, since nothing
    can answer them, and an id is answered once.

    :param pending: The snapshot's :data:`PENDING_KEY` value.
    :returns: Verdicts in payload order, empty when nothing is
        answerable.
    """
    if not isinstance(pending, list):
        return ()
    out: list[Verdict] = []
    seen: set[str] = set()
    for item in pending:
        if not isinstance(item, dict):
            continue
        elicitation_id = item.get('elicitation_id')
        if not isinstance(elicitation_id, str) or not elicitation_id:
            continue
        if elicitation_id in seen:
            continue
        seen.add(elicitation_id)
        out.append(_verdict(elicitation_id, item))
    return tuple(out)


def _verdict(elicitation_id: str, item: dict[object, object]) -> Verdict:
    """
    Choose the answer for one pending entry.

    :param elicitation_id: The entry's correlation id.
    :param item: The entry, as the server sent it.
    :returns: A decline with a note for a question, else an accept.
    """
    if _is_question(item):
        return Verdict(
            elicitation_id, 'decline', {'feedback': ASK_IN_TEXT}
        )
    return Verdict(elicitation_id, 'accept')


def _is_question(item: dict[object, object]) -> bool:
    """
    Whether an entry is a question picker rather than a permission.

    Omnigent names the gated tool in ``params.tool_name`` on every
    Claude permission prompt.

    :param item: One entry of the pending list.
    :returns: ``True`` for an AskUserQuestion prompt.
    """
    params = item.get('params')
    if not isinstance(params, dict):
        return False
    return params.get('tool_name') == _QUESTION_TOOL
