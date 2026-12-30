"""Publishing with the pipeline's own token: auth, redaction, retry.

A run publishes with a token handed to the runner, not with whatever
credentials the host holds. The token reaches only the publishing
child processes, through ``GH_TOKEN``, and is scrubbed from anything
they print.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import click

if TYPE_CHECKING:
    from collections.abc import Callable

#: Put before a ``git`` publish command's subcommand when a token is
#: set, so the push authenticates with that token.
#:
#: git never reads ``GH_TOKEN`` itself: only ``gh`` does. So a push
#: given the token in its environment still asked git's own credential
#: helpers, and on a host whose git has none it failed with ``fatal:
#: could not read Username for 'https://github.com'``. Live, a module
#: that had passed every gate could not publish.
#:
#: The empty helper first clears any helper the host's git config
#: lists, so the push never falls back to the host's own identity.
#: Then ``gh auth git-credential`` answers with ``GH_TOKEN``, and only
#: for github.com: the token is never offered to another host.
_TOKEN_HELPER = (
    '-c', 'credential.helper=',
    '-c', 'credential.https://github.com.helper=!gh auth git-credential',
)


def with_token_helper(cmd: list[str]) -> list[str]:
    """
    Make a ``git`` publish command authenticate with ``GH_TOKEN``.

    :param cmd: A publish argv: ``git ...`` or ``gh ...``.
    :returns: *cmd* with :data:`_TOKEN_HELPER` after ``git``; a ``gh``
        command, which reads ``GH_TOKEN`` itself, unchanged.
    """
    if not cmd or cmd[0] != 'git':
        return cmd
    return [cmd[0], *_TOKEN_HELPER, *cmd[1:]]


def redact(text: str, secret: str | None) -> str:
    """
    Blank *secret* out of *text*.

    git and gh can echo a credential back in their error output, and
    that output is interpolated into the exception a failed command
    raises. Scrubbing it keeps a token out of terminals and logs.

    :param text: The text to scrub.
    :param secret: The value to remove, or ``None`` for a no-op.
    :returns: *text* with every occurrence of *secret* replaced.
    """
    if not secret:
        return text
    return text.replace(secret, '***')


#: Substrings that mark a failed publish as a CREDENTIAL failure
#: rather than a repository one, lower-cased for matching. Only these
#: earn the one re-read-and-retry in
#: :meth:`PublishIdentity.run_publish` — a missing branch or a
#: protected base must fail immediately, not get tried twice with a
#: different token.
#:
#: The first entry is verbatim from the live failure this exists for:
#: ``remote: Invalid username or token. Password authentication is not
#: supported for Git operations.`` / ``fatal: Authentication failed``.
_AUTH_FAILURE_MARKERS = (
    'invalid username or token',
    'authentication failed',
    'bad credentials',
    'could not read username',
    'requires authentication',
    'http 401',
    '401 unauthorized',
)


def looks_like_auth_failure(text: str) -> bool:
    """
    Whether a failed publish looks like a REJECTED CREDENTIAL.

    Deliberately narrow. Re-reading the token and retrying is only ever
    right when the token itself was the problem; retrying a "branch
    already exists" or a protected-base rejection just runs a failing
    command twice and doubles the time to the error.

    :param text: The failure text (git/gh stderr, already redacted).
    :returns: ``True`` when the failure names a credential problem.
    """
    lowered = text.lower()
    return any(marker in lowered for marker in _AUTH_FAILURE_MARKERS)


class PublishIdentity:
    """
    Runs publish commands as the identity that pushes and opens PRs.

    :param run: Command runner, called as ``run(cmd)`` or
        ``run(cmd, env=...)``.
    :param publish_token: Token for the identity that pushes and opens
        PRs (a dedicated pipeline account, say, rather than the human
        running this), OR a zero-arg callable returning one. ``None`` =
        use whatever git/gh credentials the host already has.
        **Prefer the callable**: publish happens at the END of a run
        that may have taken hours, and a token captured at startup can
        be rotated or expired by then — which cost a finished module
        its pull request. A callable is read lazily and re-read once if
        the credential is rejected. See :meth:`run_publish`.
    """

    def __init__(
        self,
        *,
        run: Callable[..., str],
        publish_token: str | Callable[[], str | None] | None,
    ) -> None:
        self._run = run
        # Normalise both forms to a provider so there is one code path.
        # A plain string stays supported (tests and direct callers).
        self._publish_token_provider: Callable[[], str | None] = (
            publish_token
            if callable(publish_token)
            else (lambda: publish_token)
        )
        self._publish_token: str | None = None
        self._publish_token_read = False

    def publish_token(self, *, refresh: bool = False) -> str | None:
        """
        The publish credential, read lazily and cached.

        LAZY on purpose. Publish is the LAST thing a run does, and a
        run can take hours; a token read at startup and held in memory
        is a token that may have been rotated or expired by the time it
        is used. That is not hypothetical — it cost a finished module
        its pull request, after every stage had passed.

        :param refresh: Re-read even when a value is already cached.
            Used once, after a credential is rejected.
        :returns: The token, or ``None`` when the run publishes on the
            host's own git/gh credentials.
        """
        if refresh or not self._publish_token_read:
            self._publish_token = self._publish_token_provider()
            self._publish_token_read = True
        return self._publish_token

    def run_publish(self, cmd: list[str]) -> str:
        """
        Run a publish command as the publish identity.

        The token is injected into THIS child's environment only —
        never into the manager's own process (where every later
        subprocess would inherit it) and never into argv (where ``ps``
        and the failure message would expose it). With no token
        configured the command runs exactly as before, on the host's
        own credentials. A ``git`` command gets a credential helper
        that answers with the token (:func:`with_token_helper`): git
        never reads ``GH_TOKEN`` itself.

        A REJECTED credential — and only that, see
        :func:`looks_like_auth_failure` — gets the token re-read once
        and the command retried. A rotation mid-run is ordinary
        (expiry, a re-issued PAT), and the alternative is throwing away
        a whole finished module's publish over a value that is sitting
        correct in the credential store.

        :param cmd: The ``git push`` / ``gh`` argv.
        :returns: Captured stdout.
        :raises click.ClickException: On failure, with the token
            scrubbed from the message.
        """
        token = self.publish_token()
        if token is None:
            return self._run(cmd)
        cmd = with_token_helper(cmd)
        try:
            return self._run(cmd, env={**os.environ, 'GH_TOKEN': token})
        except click.ClickException as exc:
            # `from None` throughout: the original's traceback and args
            # may carry the token.
            detail = redact(str(exc), token)
            if not looks_like_auth_failure(detail):
                raise click.ClickException(detail) from None
        try:
            fresh = self.publish_token(refresh=True)
        except Exception as exc:
            # The re-read failed. Report the ORIGINAL rejection, which
            # is the failure that matters, and name this as a footnote.
            raise click.ClickException(
                f'{detail}\n\n(the publish token was rejected, and '
                f're-reading it also failed: {exc})'
            ) from None
        if fresh is None or fresh == token:
            raise click.ClickException(
                f'{detail}\n\n(the publish token was rejected, and '
                f'the credential store still holds the same value — so '
                f'the token itself is expired or lacks access to this '
                f'repository, rather than being stale in this process.)'
            ) from None
        click.echo(
            '[publish] the token was rejected and the credential store '
            'now holds a different one (rotated mid-run?) — retrying '
            'once with the current value.'
        )
        try:
            return self._run(cmd, env={**os.environ, 'GH_TOKEN': fresh})
        except click.ClickException as exc:
            raise click.ClickException(
                redact(str(exc), fresh)
            ) from None
