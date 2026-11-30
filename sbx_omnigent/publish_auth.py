"""Publishing with the pipeline's own token: auth, redaction, retry.

A run publishes with a token handed to the runner, not with whatever
credentials the host holds. The token reaches only the publishing
child processes, through ``GH_TOKEN``, and is scrubbed from anything
they print.
"""

from __future__ import annotations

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
#: :meth:`WorktreeManager._run_publish` — a missing branch or a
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
