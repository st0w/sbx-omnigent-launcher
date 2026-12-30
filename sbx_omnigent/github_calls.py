"""
What a run asks of its publish repository on GitHub, besides a push.

Issues for findings, the labels they carry, the description of the
pull request the run opened, and whether the base already holds a
commit. Every call goes through the publish identity (see
:class:`~sbx_omnigent.publish_auth.PublishIdentity`), so each one
inherits its token, its retry after a rotated credential, and its
redaction. Agent text reaches GitHub only through
:func:`~sbx_omnigent.github_mentions.neutralize_mentions`.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from typing import TYPE_CHECKING

import click

from sbx_omnigent.github_commands import github_slug, pr_number
from sbx_omnigent.github_mentions import neutralize_mentions
from sbx_omnigent.tracked_issues import TrackedIssue, parse_issue_list

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

#: A git object id, short or full, SHA-1 or SHA-256.
_OBJECT_ID_RE = re.compile(r'[0-9a-f]{7,64}')

#: A branch name safe to put in a GitHub API path: no spaces, no query
#: or fragment characters, no leading dash, no ``..``.
_API_BRANCH_RE = re.compile(r'[A-Za-z0-9_][A-Za-z0-9._/-]*')


class GitHubCalls:
    """
    Issue, label and pull request calls on the publish repository.

    :param run_publish: Runs a ``gh`` argv as the publish identity and
        returns its output; see
        :meth:`~sbx_omnigent.publish_auth.PublishIdentity.run_publish`.
    """

    def __init__(self, *, run_publish: Callable[[list[str]], str]) -> None:
        self._run_publish = run_publish

    def create_issue(
        self,
        repo_url: str,
        *,
        title: str,
        body: str,
        labels: Sequence[str] = (),
    ) -> str | None:
        """
        File one issue on the publish repository.

        Goes through the publish identity, so it inherits its token,
        the rotated-credential retry and the redaction that the
        pull-request path already has.

        Best-effort by contract: a tracker that is down, a repository
        with issues disabled, or a label that does not exist must never
        fail a publish that otherwise succeeded. The finding is still in
        the reviewer report committed to the branch.

        :param repo_url: The publish repository URL.
        :param title: Issue title.
        :param body: Issue body (markdown).
        :param labels: Labels to apply. A label the repo does not have
            makes ``gh`` refuse the whole call, so this retries once
            WITHOUT any rather than losing the finding.
        :returns: The new issue's URL, or ``None`` if it could not be
            filed.
        """
        slug = github_slug(repo_url)
        base = ['gh', 'issue', 'create', '-R', slug,
                '--title', neutralize_mentions(title),
                '--body', neutralize_mentions(body)]
        label_args = [arg for name in labels for arg in ('--label', name)]
        try:
            return self._run_publish(base + label_args).strip() or None
        except click.ClickException:
            if not labels:
                return None
        try:
            return self._run_publish(base).strip() or None
        except click.ClickException:
            return None

    def ensure_labels(
        self, repo_url: str, labels: Sequence[tuple[str, str, str]]
    ) -> bool:
        """
        Create each label the publish repository does not have yet.

        Never ``--force``: a label that exists is left exactly as a
        person styled it. GitHub treats label names case-insensitively,
        so this does too.

        Best-effort like :meth:`create_issue`: an issue filed with a
        label that could not be created is retried there without labels.

        :param repo_url: The publish repository URL.
        :param labels: ``(name, colour, description)`` for each label;
            the colour is six hex digits.
        :returns: Whether every label now exists. ``False`` when the
            existing labels cannot be listed (nothing is created then,
            since every label would look missing) or a create failed.
        """
        slug = github_slug(repo_url)
        try:
            listing = json.loads(self._run_publish([
                'gh', 'label', 'list', '-R', slug,
                '--json', 'name', '--limit', '1000',
            ]))
        except (click.ClickException, ValueError):
            return False
        if not isinstance(listing, list) or not all(
            isinstance(item, dict) and isinstance(item.get('name'), str)
            for item in listing
        ):
            return False
        existing = {item['name'].casefold() for item in listing}
        ok = True
        for name, colour, description in labels:
            if name.casefold() in existing:
                continue
            try:
                self._run_publish([
                    'gh', 'label', 'create', name, '-R', slug,
                    '--color', colour, '--description', description,
                ])
            except click.ClickException:
                ok = False
        return ok

    def list_issues(
        self, repo_url: str, *, limit: int = 500
    ) -> list[TrackedIssue] | None:
        """
        Every issue on the publish repo, open and closed.

        See :mod:`sbx_omnigent.tracked_issues` for why closed ones too.

        :param repo_url: The publish repository URL.
        :param limit: Max issues to read.
        :returns: The issues, or ``None`` when they could not be read,
            which is not the same as none.
        """
        slug = github_slug(repo_url)
        try:
            return parse_issue_list(self._run_publish([
                'gh', 'issue', 'list', '-R', slug,
                '--state', 'all', '--limit', str(limit),
                '--json', 'url,title,body',
            ]))
        except click.ClickException:
            return None

    def edit_pr_body(self, repo_url: str, pr_url: str, body: str) -> None:
        """
        Replace the description of a pull request this run opened.

        Through the REST endpoint, which needs only the ``repo`` scope.
        ``gh pr edit`` also reads the PR's reviewers and teams over
        GraphQL, which a classic token needs ``read:org`` for; live,
        the publish token had only ``repo`` and ``workflow``, so every
        edit failed. The description goes in a private temporary JSON
        file rather than argv, so a failure never prints it.

        :param repo_url: The push target the PR was opened on.
        :param pr_url: The URL ``gh pr create`` printed.
        :param body: The new description.
        :raises click.ClickException: If *pr_url* is not a PR of
            *repo_url*, or the edit fails.
        """
        slug = github_slug(repo_url)
        number = pr_number(pr_url, slug)
        if number is None:
            raise click.ClickException(
                f'{pr_url.strip()!r} is not a pull request of {slug}'
            )
        payload = json.dumps({'body': neutralize_mentions(body)})
        with tempfile.TemporaryDirectory(prefix='omni-sbx-pr-') as tmp:
            path = os.path.join(tmp, 'body.json')
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, 'w', encoding='utf-8') as handle:
                handle.write(payload)
            self._run_publish([
                'gh', 'api', '--method', 'PATCH',
                f'repos/{slug}/pulls/{number}', '--input', path,
            ])

    def base_contains(
        self, repo_url: str, *, branch: str, commit: str
    ) -> bool | None:
        """
        Whether *branch* on GitHub already contains *commit*.

        GitHub's compare endpoint counts the commits reachable from
        *commit* that *branch* lacks (``ahead_by``); none means the
        branch holds it. Asked of GitHub, not the run's hub, whose
        ``origin`` may be a local checkout that has not seen a merge.

        :param repo_url: The publish repository URL.
        :param branch: The base branch, e.g. ``"main"``.
        :param commit: A commit id.
        :returns: ``True`` or ``False``, or ``None`` when it cannot be
            told: an id or branch name not safe to send, or a failed or
            unreadable answer.
        """
        if not _OBJECT_ID_RE.fullmatch(commit):
            return None
        if not _API_BRANCH_RE.fullmatch(branch) or '..' in branch:
            return None
        slug = github_slug(repo_url)
        try:
            out = self._run_publish([
                'gh', 'api', f'repos/{slug}/compare/{branch}...{commit}',
                '--jq', '.ahead_by',
            ])
        except click.ClickException:
            return None
        text = out.strip()
        if not text.isdigit():
            return None
        return int(text) == 0
