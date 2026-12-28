"""
The pull request a final plan is approved on.

Once planning and its checks are done in the planner session, the
runner commits the final plan to the module's plan path, on a branch
of its own, and opens one pull request for it with the publish token.
The person approves that pull request on GitHub, and the build starts
(see :mod:`sbx_omnigent.runner.plan_approval.github_review` for what
counts). If the plan changes after that, it goes onto the same pull
request as a new commit, which needs an approval of its own. Once an
approval is taken, the pull request is closed with a link to it: the
plan itself ships in the module's pull request, as the plan of record.

The pull request is never meant to be merged. Its branch and its
commits are the runner's: nothing else may push to it, and a head the
runner did not push is refused. The approver's request for changes ends
the wait too, and planning reopens in the planner session.
"""

from __future__ import annotations

import os
import time
import urllib.parse
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Protocol

import click

from sbx_omnigent.github_commands import github_slug, pr_number
from sbx_omnigent.github_mentions import neutralize_mentions
from sbx_omnigent.runner.plan_approval.github_review import (
    Review,
    parse_open_pulls,
    parse_plan_file,
    parse_pull,
    parse_reviews,
    verdict,
)

#: The author of the plan commit: a role, never a person.
_PLANNER = 'planner <planner@pipeline.local>'

#: Seconds between reads of the pull request while it waits.
_POLL = 30.0


class _Repo(Protocol):
    """What the plan pull request needs of the run's repositories."""

    def node_worktree_path(self, run_id: str, node_id: str) -> str:
        """:returns: A node's clone."""
        ...

    def create_node_worktree(
        self,
        run_id: str,
        node_id: str,
        *,
        from_node: str | None = None,
        base_branch: str | None = None,
        replace: bool = False,
    ) -> str:
        """:returns: A new clone for a node."""
        ...

    def write_tracked_file(
        self, worktree_path: str, relpath: str, content: str
    ) -> None:
        """Write a file a commit will carry."""
        ...

    def commit_node(
        self,
        run_id: str,
        node_id: str,
        *,
        message: str,
        author: str | None = None,
        committer_name: str = ...,
        committer_email: str = ...,
    ) -> bool:
        """:returns: Whether the node's branch advanced."""
        ...

    def hub_branch_tip(self, run_id: str, node_id: str) -> str | None:
        """:returns: The commit a node's branch points at."""
        ...

    def publish_node(
        self,
        run_id: str,
        node_id: str,
        repo_url: str,
        *,
        title: str,
        body: str,
        base_branch: str | None = None,
        remote_branch: str | None = None,
        draft: bool = True,
        open_pr: bool = True,
    ) -> str:
        """:returns: The pull request's URL, or a push summary."""
        ...

    def run_publish(self, cmd: list[str]) -> str:
        """:returns: A command's output, run with the publish token."""
        ...


@dataclass(frozen=True)
class Proposal:
    """
    A final plan, committed and on its pull request.

    :param url: The pull request's web address.
    :param number: Its number.
    :param commit: The commit holding the plan.
    :param path: The plan file's path in the repository.
    :param branch: The branch the pull request is from, deleted once
        the plan is approved.
    """

    url: str
    number: int
    commit: str
    path: str
    branch: str


class PlanPull:
    """
    Opens the plan pull request and waits for its approval.

    :param repo: The run's repositories.
    :param run_id: The run id.
    :param repo_url: The repository published to.
    :param base_branch: The branch the plan is cut from; ``None`` for
        the repository's default.
    :param approver: The numeric GitHub user id whose approval counts.
    :param poll: Seconds between reads while waiting.
    :param sleep: Waits between reads (injected in tests).
    :param echo: Where the run's console lines go.
    """

    def __init__(
        self,
        repo: _Repo,
        *,
        run_id: str,
        repo_url: str,
        base_branch: str | None,
        approver: int,
        poll: float = _POLL,
        sleep: Callable[[float], None] = time.sleep,
        echo: Callable[[str], None] = click.echo,
    ) -> None:
        self._repo = repo
        self._run_id = run_id
        self._repo_url = repo_url
        self._slug = github_slug(repo_url)
        self._base = base_branch
        self._approver = approver
        self._poll = poll
        self._sleep = sleep
        self._echo = echo
        #: The pull request of each plan stage, once opened.
        self._opened: dict[str, tuple[str, int]] = {}

    def propose(
        self,
        stage_id: str,
        plan_path: str,
        plan: str,
        *,
        accepted: Sequence[str] = (),
    ) -> Proposal:
        """
        Commit *plan* and put it on its pull request.

        :param stage_id: The plan stage.
        :param plan_path: Where the plan goes in the repository.
        :param plan: The final plan.
        :param accepted: Disputes the person accepted the plan over,
            listed on the pull request so they are seen where the plan
            is approved.
        :returns: The pull request and the commit to approve.
        :raises click.ClickException: When git or GitHub fails, or the
            pull request opened is not one of the repository's.
        """
        node = f'{stage_id}-approval'
        clone = self._repo.node_worktree_path(self._run_id, node)
        if not os.path.isdir(clone):
            # replace: a resumed run builds on the branch an earlier
            # attempt pushed, so the push that follows is a fast
            # forward of the pull request it already opened.
            clone = self._repo.create_node_worktree(
                self._run_id, node, base_branch=self._base, replace=True
            )
        self._repo.write_tracked_file(clone, plan_path, plan)
        self._repo.commit_node(
            self._run_id,
            node,
            message=f'docs: propose the plan of {stage_id} for approval',
            author=_PLANNER,
        )
        url, number = self._push(stage_id, node, accepted)
        # Read after the push: it may merge the base's tip in first
        # (see :mod:`sbx_omnigent.base_sync`), and the commit to approve
        # is the one GitHub shows.
        commit = self._repo.hub_branch_tip(self._run_id, node)
        if commit is None:
            raise click.ClickException(
                f'the plan of {stage_id} was committed, but its branch '
                f'cannot be found'
            )
        return Proposal(
            url=url,
            number=number,
            commit=commit,
            path=plan_path,
            branch=self._branch(stage_id),
        )

    def wait(self, proposal: Proposal, plan: str) -> Review:
        """
        Block until the approver approves *proposal*, or asks changes.

        There is no time limit, as with any plan approval. A read that
        fails is tried again; why the reviews cannot approve the plan
        yet is printed whenever it changes.

        :param proposal: The plan's pull request and commit.
        :param plan: The final plan.
        :returns: The approving review, or the approver's request for
            changes to this commit (its ``state`` tells which).
        """
        said: str | None = None
        while True:
            found = self._read(proposal, plan)
            if isinstance(found, Review):
                return found
            if found is not None and found != said:
                self._echo(f'[plan] {proposal.url}: {found}')
            said = found
            self._sleep(self._poll)

    def close(self, proposal: Proposal, review: Review) -> None:
        """
        Close the pull request once its approval is taken.

        Best-effort: the build has its approval whatever happens here.

        :param proposal: The plan's pull request.
        :param review: The approving review.
        """
        base = f'repos/{self._slug}'
        note = neutralize_mentions(
            f'Approved in {review.html_url}. The build has started; '
            f'the plan ships with the code as the plan of record.'
        )
        try:
            self._repo.run_publish([
                'gh', 'api', '--method', 'POST',
                f'{base}/issues/{proposal.number}/comments',
                '-f', f'body={note}',
            ])
            self._repo.run_publish([
                'gh', 'api', '--method', 'PATCH',
                f'{base}/pulls/{proposal.number}', '-f', 'state=closed',
            ])
        except click.ClickException as exc:
            self._echo(f'[plan] could not close {proposal.url}: {exc}')
            # Deleting the head branch of a pull request still open
            # would close it with no comment saying why.
            return
        self._delete_branch(proposal)

    def _delete_branch(self, proposal: Proposal) -> None:
        """
        Delete the plan's branch, if it still holds the approved commit.

        Nothing reads the branch once the approval is taken: the plan
        of record comes from the run's saved plan, and a resume checks
        the approval at the approved commit, which the closed pull
        request keeps readable (checked live on 2026-12-28, after
        three plan branches were deleted by hand). A branch whose tip
        moved holds work the runner did not push, so it is left.
        Best-effort, like closing.

        :param proposal: The plan's pull request, closed.
        """
        ref = f'repos/{self._slug}/git/ref/heads/{proposal.branch}'
        try:
            tip = self._repo.run_publish(
                ['gh', 'api', ref, '--jq', '.object.sha']
            ).strip()
            if tip != proposal.commit:
                self._echo(
                    f'[plan] left {proposal.branch}: it moved to '
                    f'{tip[:12]} after the approval of '
                    f'{proposal.commit[:12]}'
                )
                return
            self._repo.run_publish([
                'gh', 'api', '--method', 'DELETE',
                f'repos/{self._slug}/git/refs/heads/{proposal.branch}',
            ])
        except click.ClickException as exc:
            self._echo(f'[plan] left {proposal.branch}: {exc}')
            return
        self._echo(f'[plan] deleted {proposal.branch}: the plan is approved')

    def _branch(self, stage_id: str) -> str:
        """
        The branch a plan's pull request is from.

        :param stage_id: The plan stage.
        :returns: ``plan/<run>/<stage>``.
        """
        return f'plan/{self._run_id}/{stage_id}'

    def _push(
        self, stage_id: str, node: str, accepted: Sequence[str]
    ) -> tuple[str, int]:
        """
        Push the plan branch, opening its pull request the first time.

        :param stage_id: The plan stage.
        :param node: The plan branch's node.
        :param accepted: Disputes accepted, for the description.
        :returns: The pull request's URL and number.
        :raises click.ClickException: When the pull request opened is
            not one of the repository's.
        """
        branch = self._branch(stage_id)
        if stage_id not in self._opened:
            found = self._find_open(branch)
            if found is not None:
                self._opened[stage_id] = found
        opened = self._opened.get(stage_id)
        url = self._repo.publish_node(
            self._run_id,
            node,
            self._repo_url,
            title=f'Plan for approval: {self._run_id} {stage_id}',
            body=_description(accepted),
            base_branch=self._base,
            remote_branch=branch,
            draft=False,
            open_pr=opened is None,
        )
        if opened is not None:
            return opened
        number = pr_number(url, self._slug)
        if number is None:
            raise click.ClickException(
                f'{url.strip()!r} is not a pull request of {self._slug}'
            )
        self._opened[stage_id] = (url.strip(), number)
        return self._opened[stage_id]

    def _find_open(self, branch: str) -> tuple[str, int] | None:
        """
        The pull request an earlier attempt of this run opened.

        :param branch: The plan branch.
        :returns: Its URL and number, or ``None`` when none is open.
        :raises click.ClickException: When GitHub's answer cannot be
            read, or more than one is open: opening another would leave
            two pull requests for one plan.
        """
        owner = self._slug.split('/', 1)[0]
        found = parse_open_pulls(self._repo.run_publish([
            'gh', 'api',
            f'repos/{self._slug}/pulls?head={owner}:{branch}&state=open',
        ]))
        if found is None:
            raise click.ClickException(
                f'cannot tell whether {branch} already has a pull request: '
                f'GitHub answered in a shape this runner cannot read'
            )
        if len(found) > 1:
            raise click.ClickException(
                f'{branch} has two or more open pull requests; close all '
                f'but one, then resume'
            )
        return (found[0].html_url, found[0].number) if found else None

    def _read(self, proposal: Proposal, plan: str) -> Review | str | None:
        """
        Read the pull request and decide on it once.

        :param proposal: The plan's pull request and commit.
        :param plan: The final plan.
        :returns: The approving review, or a request for changes; why
            none can approve it yet; or ``None`` while it simply waits.
        """
        base = f'repos/{self._slug}'
        path = urllib.parse.quote(proposal.path)
        try:
            pull = parse_pull(self._repo.run_publish(
                ['gh', 'api', f'{base}/pulls/{proposal.number}']
            ))
            reviews = parse_reviews(self._repo.run_publish([
                'gh', 'api', '--paginate', '--jq', '.[]',
                f'{base}/pulls/{proposal.number}/reviews',
            ]))
            plan_file = parse_plan_file(self._repo.run_publish([
                'gh', 'api', f'{base}/contents/{path}?ref={proposal.commit}',
            ]))
        except click.ClickException as exc:
            return f'could not read the pull request: {exc}'
        if pull is None or reviews is None:
            return 'GitHub answered in a shape this runner cannot read'
        found = verdict(
            pull=pull,
            reviews=reviews,
            plan_file=plan_file,
            approver=self._approver,
            commit=proposal.commit,
            plan=plan,
        )
        return found.review or found.changes or found.reason


def _description(accepted: Sequence[str]) -> str:
    """
    The plan pull request's description.

    :param accepted: Disputes the plan was accepted over.
    :returns: The description.
    """
    lines = [
        'The final plan of this run, for approval. Approve this pull '
        'request (Review changes, then Approve) to start the build.',
        '',
        'Do not merge it: the runner closes it once the approval is '
        'taken, and the plan ships with the code as its plan of record. '
        'To change the plan, choose Request changes and say what: '
        'planning reopens in the planner session, and the changed plan '
        'arrives here as a new commit that needs a new approval.',
    ]
    if accepted:
        lines += [
            '',
            '## Accepted over these disputes from the plan check',
            '',
            *(f'- {claim}' for claim in accepted),
        ]
    return '\n'.join(lines)
