"""
Mint a GitHub App installation token, for publishing as the App.

A run can publish as a GitHub App rather than as a person: an App
needs no paid seat, and it is never a person, so it can never approve
a plan it proposed. An App's installation token lasts an hour, so it is
minted fresh, from the App's private key, by the command the runner is
given as ``--publish-token-command``::

    python -m sbx_omnigent.github_app_token --app-id <id> \\
        --installation-id <id> --key /path/to/app-key.pem \\
        --repo <owner>/<repo>

It prints only the token. The key never leaves this host: the JWT that
asks for the token is signed with the ``openssl`` command, so the
launcher needs no cryptography library. The token asked for is held to
what a run does (contents, pull requests and issues; metadata to read)
and, with ``--repo``, to those repositories.

With ``--read-only`` it asks only to read the same things, and what CI
and scanners report on the repository, for an agent account that reads
repositories but never writes. Such an agent has an App of its own,
installed only on the repositories it may read, so GitHub holds it to
them wherever the key goes. The agent never holds
the key: systemd runs this command as the key's owner for each
connection to a socket only the agent may open, and the agent reads a
token that expires within the hour
(:mod:`sbx_omnigent.github_token_socket`).

The key file must be a regular file that only its owner may read or
write: whoever reads it can mint tokens for every repository the App is
installed on.
"""

from __future__ import annotations

import base64
import json
import os
import ssl
import stat
import subprocess
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

import click
from pydantic import BaseModel, ConfigDict, Field, StrictStr, ValidationError

#: GitHub's API host. Fixed: the token request never goes elsewhere.
API_HOST = 'api.github.com'

#: What the token may do: exactly what a run does, never more.
PERMISSIONS = {
    'contents': 'write',
    'pull_requests': 'write',
    'issues': 'write',
    'metadata': 'read',
}

#: What a read-only token may do: read what a run may write, and every
#: way CI and scanners report on a repository, so an agent can see why
#: a check failed: Actions runs and logs, check runs (what CI Apps and
#: ``gh pr checks`` use), commit statuses, code scanning alerts
#: (``security_events``) and Dependabot alerts
#: (``vulnerability_alerts``). Secret scanning alerts are left out:
#: they hold the leaked secrets themselves. Every reader App must grant
#: all of these: GitHub refuses the whole request for a permission its
#: installation lacks.
READ_PERMISSIONS = {
    'actions': 'read',
    'checks': 'read',
    'statuses': 'read',
    'security_events': 'read',
    'vulnerability_alerts': 'read',
    'contents': 'read',
    'pull_requests': 'read',
    'issues': 'read',
    'metadata': 'read',
}

#: Seconds the JWT is backdated, for a clock slightly ahead of GitHub's.
_BACKDATE = 60

#: Seconds the JWT lasts; GitHub allows at most ten minutes.
_LIFETIME = 540

#: Sends a POST to :data:`API_HOST`: ``(path, body, headers)`` to
#: ``(status, response body)``.
Post = Callable[[str, bytes, dict[str, str]], tuple[int, bytes]]

#: Signs bytes with the key at a path, RS256.
Sign = Callable[[bytes, Path], bytes]


class _Answer(BaseModel):
    """GitHub's answer to a token request; only the token is read."""

    model_config = ConfigDict(frozen=True, extra='ignore')

    token: StrictStr = Field(min_length=1)


def key_file(path: str) -> Path:
    """
    Refuse a key file that others could read, or that is not a file.

    :param path: ``--key``.
    :returns: The key's path.
    :raises click.ClickException: For a link, anything but a regular
        file, or a file its group or others may read or write.
    """
    try:
        found = os.lstat(path)
    except OSError as exc:
        raise click.ClickException(
            f'cannot read the App key {path}: {exc.strerror}'
        ) from None
    if stat.S_ISLNK(found.st_mode) or not stat.S_ISREG(found.st_mode):
        raise click.ClickException(
            f'the App key {path} must be a regular file, not a link'
        )
    if found.st_mode & 0o077:
        raise click.ClickException(
            f'the App key {path} may be read or written by its group or '
            f'others (mode {stat.S_IMODE(found.st_mode):04o}): whoever '
            f'reads it can act as the App. Make it 0600.'
        )
    return Path(path)


def repo_names(repos: Sequence[str]) -> list[str]:
    """
    The repository names to hold the token to.

    :param repos: ``--repo`` values, each ``<owner>/<name>``.
    :returns: Their names, which is what GitHub asks for.
    :raises click.BadParameter: For a value that is not
        ``<owner>/<name>``, or repositories of different owners (one
        installation belongs to one account).
    """
    owners = set()
    names = []
    for repo in repos:
        owner, _, name = repo.partition('/')
        if not owner or not name or '/' in name:
            raise click.BadParameter(
                f'{repo!r} is not <owner>/<repo>', param_hint='--repo'
            )
        owners.add(owner)
        names.append(name)
    if len(owners) > 1:
        raise click.BadParameter(
            'every --repo must belong to the one account the App is '
            'installed on',
            param_hint='--repo',
        )
    return names


def app_jwt(app_id: int, key: Path, *, now: float, sign: Sign) -> str:
    """
    The JWT that proves the request comes from the App.

    :param app_id: The App's id, from its settings page.
    :param key: The App's private key.
    :param now: The time, in seconds since the epoch.
    :param sign: Signs bytes with the key.
    :returns: ``<header>.<claims>.<signature>``, base64url.
    """
    header = _b64url(_compact({'alg': 'RS256', 'typ': 'JWT'}))
    claims = _b64url(_compact({
        'iat': int(now) - _BACKDATE,
        'exp': int(now) + _LIFETIME,
        'iss': str(app_id),
    }))
    signed = f'{header}.{claims}'
    return f'{signed}.{_b64url(sign(signed.encode(), key))}'


def mint(
    app_id: int,
    installation_id: int,
    key: Path,
    *,
    repos: Sequence[str] = (),
    permissions: Mapping[str, str] = PERMISSIONS,
    clock: Callable[[], float] = time.time,
    sign: Sign | None = None,
    post: Post | None = None,
) -> str:
    """
    Ask GitHub for an installation token.

    :param app_id: The App's id.
    :param installation_id: Its installation's id.
    :param key: The App's private key, already checked.
    :param repos: Repository names to hold the token to; empty for
        every repository the installation may reach.
    :param permissions: What the token may do: :data:`PERMISSIONS` to
        publish, :data:`READ_PERMISSIONS` to read.
    :param clock: The time (injected in tests).
    :param sign: Signs with the key; :func:`openssl_sign` by default.
    :param post: Sends the request; :func:`https_post` by default.
    :returns: The token.
    :raises click.ClickException: When the key cannot sign, or GitHub
        refuses or answers without a token. The message never holds
        the key, the JWT or a token.
    """
    jwt = app_jwt(app_id, key, now=clock(), sign=sign or openssl_sign)
    body: dict[str, object] = {'permissions': dict(permissions)}
    if repos:
        body['repositories'] = list(repos)
    status, answer = (post or https_post)(
        f'/app/installations/{installation_id}/access_tokens',
        json.dumps(body).encode(),
        {
            'Accept': 'application/vnd.github+json',
            'Authorization': f'Bearer {jwt}',
            'X-GitHub-Api-Version': '2022-11-28',
            'User-Agent': 'sbx-omnigent-launcher',
            'Content-Type': 'application/json',
        },
    )
    if status != 201:
        raise click.ClickException(
            f'GitHub refused a token for installation {installation_id} '
            f'of App {app_id}: HTTP {status}: {_message(answer, jwt)}'
        )
    try:
        return _Answer.model_validate_json(answer).token
    except ValidationError:
        raise click.ClickException(
            'GitHub answered the token request without a token'
        ) from None


def openssl_sign(data: bytes, key: Path) -> bytes:
    """
    Sign *data* with *key*, RS256, using the ``openssl`` command.

    :param data: What to sign.
    :param key: The private key.
    :returns: The signature.
    :raises click.ClickException: If openssl fails.
    """
    try:
        proc = subprocess.run(
            ['openssl', 'dgst', '-sha256', '-sign', str(key)],
            input=data, capture_output=True, check=False,
        )
    except OSError as exc:
        raise click.ClickException(
            f'cannot run openssl to sign with the App key: {exc.strerror}'
        ) from None
    if proc.returncode != 0:
        detail = proc.stderr.decode(errors='replace').strip()
        raise click.ClickException(
            f'openssl could not sign with the App key {key}: {detail}'
        )
    return proc.stdout


def https_post(
    path: str, body: bytes, headers: dict[str, str]
) -> tuple[int, bytes]:
    """
    POST to GitHub's API over HTTPS, its certificate verified.

    :param path: The request path, under :data:`API_HOST`.
    :param body: The request body.
    :param headers: The request headers.
    :returns: The status and the response body; an error status is
        returned with its body, not raised.
    :raises click.ClickException: If GitHub cannot be reached.
    """
    request = urllib.request.Request(
        f'https://{API_HOST}{path}', data=body, headers=headers,
        method='POST',
    )
    try:
        with _https_only().open(request, timeout=30) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()
    except OSError as exc:
        raise click.ClickException(
            f'cannot reach {API_HOST}: {exc}'
        ) from None


def _https_only() -> urllib.request.OpenerDirector:
    """
    A urllib opener that opens https URLs and nothing else.

    ``urllib.request.urlopen`` also opens ``file://``, ``ftp://`` and
    ``data:`` URLs, and follows redirects; the token request needs
    neither. Any other scheme reaches
    :class:`~urllib.request.UnknownHandler` and is refused, and the
    certificate is verified against the system's trust store.

    :returns: The opener.
    """
    opener = urllib.request.OpenerDirector()
    for handler in (
        urllib.request.ProxyHandler(),
        urllib.request.UnknownHandler(),
        urllib.request.HTTPSHandler(context=ssl.create_default_context()),
        urllib.request.HTTPDefaultErrorHandler(),
        urllib.request.HTTPErrorProcessor(),
    ):
        opener.add_handler(handler)
    return opener


def _message(answer: bytes, jwt: str) -> str:
    """
    GitHub's own message from an error answer, with the JWT removed.

    :param answer: The response body.
    :param jwt: The JWT sent, which is never printed.
    :returns: Its ``message``, or the start of the body.
    """
    try:
        found = json.loads(answer)
    except ValueError:
        found = None
    text = (
        str(found.get('message'))
        if isinstance(found, dict) and 'message' in found
        else answer.decode(errors='replace')[:200]
    )
    return text.replace(jwt, '***')


def _compact(value: dict[str, object]) -> bytes:
    """:returns: *value* as compact JSON."""
    return json.dumps(value, separators=(',', ':')).encode()


def _b64url(data: bytes) -> str:
    """:returns: *data* in base64url, without padding."""
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode()


@click.command('github-app-token')
@click.option('--app-id', required=True, type=click.IntRange(min=1))
@click.option('--installation-id', required=True, type=click.IntRange(min=1))
@click.option('--key', 'key_path', required=True, help='The App key (.pem).')
@click.option(
    '--repo',
    'repos',
    multiple=True,
    help='<owner>/<repo> to hold the token to; repeat for several.',
)
@click.option(
    '--read-only',
    is_flag=True,
    help='Ask only to read: contents, pull requests, issues and CI.',
)
def main(
    app_id: int,
    installation_id: int,
    key_path: str,
    repos: tuple[str, ...],
    read_only: bool,
) -> None:
    """Print a GitHub App installation token, and nothing else."""
    token = mint(
        app_id,
        installation_id,
        key_file(key_path),
        repos=repo_names(repos),
        permissions=READ_PERMISSIONS if read_only else PERMISSIONS,
    )
    click.echo(token)


if __name__ == '__main__':
    main()
