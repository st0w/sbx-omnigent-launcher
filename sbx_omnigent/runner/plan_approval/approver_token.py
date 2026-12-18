"""
The publish token must never act as the plan's approver.

A plan approved on GitHub proves the approver approved it only while
nothing the runner holds can approve as them. So before anything else
starts, the runner asks GitHub whose the publish token is:

- a token that can say which user it acts as (``GET /user``) is a
  person's, and is refused when that person is the approver;
- a token that cannot, but can list its installation's repositories
  (``GET /installation/repositories``), is a GitHub App's installation
  token: an App is never a person, so it can never approve as one;
- a token that answers neither is refused, since nothing can be told.

``/user`` is asked first, so a token that answers it is held to the
approver check whatever else it can do.
"""

from __future__ import annotations

import re
from collections.abc import Callable

import click

#: A GitHub user id, as ``gh api user --jq .id`` prints it.
_USER_ID = re.compile(r'[1-9][0-9]*')

#: A count, as ``--jq .total_count`` prints it.
_COUNT = re.compile(r'0|[1-9][0-9]*')

#: Who a user's token acts as.
_WHO = ['gh', 'api', 'user', '--jq', '.id']

#: What an App installation's token may reach; only one can ask.
_INSTALLATION = [
    'gh', 'api', 'installation/repositories', '--jq', '.total_count',
]


def refuse_approver_token(
    run_publish: Callable[[list[str]], str], approver: int
) -> None:
    """
    Refuse a publish token that acts as the plan's approver.

    Its holder could approve the plan as the approver, and the runner
    could not tell. Asked of GitHub before anything else starts, so the
    refusal costs seconds.

    :param run_publish: Runs a command with the publish token.
    :param approver: The approver's numeric GitHub user id.
    :raises click.ClickException: When the token acts as the approver,
        or whose it is cannot be told.
    """
    try:
        answer = run_publish(_WHO).strip()
    except click.ClickException as exc:
        _require_installation(run_publish, exc)
        return
    if not _USER_ID.fullmatch(answer):
        raise click.ClickException(
            'cannot tell which GitHub account the publish token acts as: '
            'GitHub answered in a shape this runner cannot read'
        )
    if int(answer) == approver:
        raise click.ClickException(
            f'the publish token acts as the plan approver (GitHub user '
            f'{approver}): anything holding it could approve the plan '
            f'as them. Publish with a token of another account.'
        )


def _require_installation(
    run_publish: Callable[[list[str]], str], refused: click.ClickException
) -> None:
    """
    Pass a GitHub App installation token; refuse anything else.

    :param run_publish: Runs a command with the publish token.
    :param refused: Why ``GET /user`` failed, named in a refusal.
    :raises click.ClickException: When the token is not an
        installation's either, or its answer cannot be read.
    """
    try:
        answer = run_publish(_INSTALLATION).strip()
    except click.ClickException as exc:
        raise click.ClickException(
            f'cannot tell which GitHub account the publish token acts '
            f'as, so a plan approval could not be trusted: as a user, '
            f'{refused.format_message()}; as a GitHub App installation, '
            f'{exc.format_message()}'
        ) from None
    if not _COUNT.fullmatch(answer):
        raise click.ClickException(
            'cannot tell which GitHub account the publish token acts as: '
            'GitHub answered in a shape this runner cannot read'
        )
