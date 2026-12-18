"""
Read a read-only GitHub token from a token socket, for git and gh.

An agent account that reads GitHub never holds an App key. systemd
listens on a socket that only that account may connect to, and for
each connection runs the fixed mint command
(:mod:`sbx_omnigent.github_app_token` with ``--read-only``) as the
key's owner, its output sent back on the socket (see
``deploy/host/gh-reader-PROJECT.socket``). The agent can pass nothing:
no arguments, no environment, no input. It receives a token that
expires within the hour.

A socket, not sudo: the agents' hosts run with ``NoNewPrivileges``,
under which sudo cannot work, and that flag stays.

This prints the token, for a ``gh`` wrapper to put in ``GH_TOKEN``::

    python -I -m sbx_omnigent.github_token_socket \\
        --socket /run/gh-reader/proj.sock token

and is git's credential helper for ``https://github.com`` only, given
as ``git-credential`` in place of ``token`` (docs/PIPELINES.md shows
the git config line).

A mint that fails closes the socket with nothing sent; its reason is in
the journal of the socket's service, never on the socket.
"""

from __future__ import annotations

import socket
import sys
from pathlib import Path

import click
from pydantic import BaseModel, ConfigDict, Field, StrictStr, ValidationError

#: Seconds to wait for a token: the mint signs a JWT and asks GitHub.
_TIMEOUT = 30.0

#: Bytes past which an answer cannot be one token.
_MAX_ANSWER = 65_536

#: The only host git is given a token for.
_GITHUB = 'github.com'


class _Token(BaseModel):
    """The token the socket sent: printable ASCII, with no spaces."""

    model_config = ConfigDict(frozen=True)

    value: StrictStr = Field(pattern=r'^[!-~]+$')


class CredentialRequest(BaseModel):
    """What git asks a credential helper; only the target is read."""

    model_config = ConfigDict(frozen=True, extra='ignore')

    protocol: StrictStr | None = None
    host: StrictStr | None = None


def read_token(path: Path, *, timeout: float = _TIMEOUT) -> str:
    """
    Connect to the token socket and read the token it sends.

    :param path: The token socket.
    :param timeout: Seconds to wait for the whole answer.
    :returns: The token.
    :raises click.ClickException: When the socket cannot be reached,
        sends nothing in time, closes without a token, or sends
        anything but one token. The message never holds the answer.
    """
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(timeout)
        try:
            conn.connect(str(path))
            answer = _receive(conn, path)
        except TimeoutError:
            raise click.ClickException(
                f'the token socket {path} sent no token within '
                f'{timeout:g} s'
            ) from None
        except OSError as exc:
            raise click.ClickException(
                f'cannot read a token from {path}: {exc.strerror or exc}'
            ) from None
    return _token(answer, path)


def _receive(conn: socket.socket, path: Path) -> bytes:
    """
    Read until the socket closes.

    :param conn: The connected socket.
    :param path: Its path, for the refusal.
    :returns: Everything sent.
    :raises click.ClickException: Past :data:`_MAX_ANSWER` bytes.
    """
    chunks: list[bytes] = []
    size = 0
    while chunk := conn.recv(4096):
        size += len(chunk)
        if size > _MAX_ANSWER:
            raise click.ClickException(
                f'the token socket {path} sent an answer longer than '
                f'{_MAX_ANSWER} bytes: not a token'
            )
        chunks.append(chunk)
    return b''.join(chunks)


def _token(answer: bytes, path: Path) -> str:
    """
    The token in the socket's answer.

    :param answer: What the socket sent: one token and a newline.
    :param path: The socket's path, for the refusal.
    :returns: The token.
    :raises click.ClickException: For an empty answer (the mint
        failed) or anything but one token. A token must be one line
        of printable ASCII, so it can never add a line to what git
        reads from the helper.
    """
    if not answer:
        raise click.ClickException(
            f'the token socket {path} closed without a token: the mint '
            f'failed, and its reason is in the journal of the '
            f"socket's service"
        )
    try:
        text = answer.removesuffix(b'\n').decode('ascii')
        return _Token.model_validate({'value': text}).value
    except (UnicodeDecodeError, ValidationError):
        raise click.ClickException(
            f'the token socket {path} sent something that is not a token'
        ) from None


def credential_request(text: str) -> CredentialRequest:
    """
    Read what git sends a credential helper.

    :param text: ``key=value`` lines, ending at a blank line or the
        end. A line without ``=`` is skipped; unknown keys are ignored,
        since the format is git's.
    :returns: The request.
    """
    fields: dict[str, str] = {}
    for line in text.splitlines():
        if not line:
            break
        key, sep, value = line.partition('=')
        if sep:
            fields[key] = value
    return CredentialRequest.model_validate(fields)


def wants_github(request: CredentialRequest) -> bool:
    """
    :param request: What git asked.
    :returns: Whether it is for https://github.com, the only target
        a token is given for.
    """
    return request.protocol == 'https' and request.host == _GITHUB


def _absolute(
    _ctx: click.Context, _param: click.Parameter, value: Path
) -> Path:
    """
    :returns: *value*, an absolute path.
    :raises click.BadParameter: For a relative one, which would be
        read from whatever folder the caller is in.
    """
    if not value.is_absolute():
        raise click.BadParameter('must be an absolute path')
    return value


@click.group('github-token-socket')
@click.option(
    '--socket',
    'socket_path',
    required=True,
    type=click.Path(path_type=Path),
    callback=_absolute,
    help='The token socket.',
)
@click.pass_context
def main(ctx: click.Context, socket_path: Path) -> None:
    """Read a read-only GitHub token from a token socket."""
    ctx.obj = socket_path


@main.command('token')
@click.pass_obj
def token_command(socket_path: Path) -> None:
    """Print the token, and nothing else."""
    click.echo(read_token(socket_path))


@main.command('git-credential')
@click.argument('operation')
@click.pass_obj
def git_credential(socket_path: Path, operation: str) -> None:
    """
    Answer git as a credential helper.

    Only ``get`` is answered, and only for https://github.com; git's
    ``store`` and ``erase`` do nothing, since every token is minted
    fresh and kept nowhere.
    """
    if operation != 'get':
        return
    request = credential_request(sys.stdin.read())
    if not wants_github(request):
        return
    token = read_token(socket_path)
    click.echo(f'username=x-access-token\npassword={token}')


if __name__ == '__main__':
    main()
