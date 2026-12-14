"""
Codex (OpenAI) credential seeding for sbx microVMs.

The third supported harness, beside Claude and agy. Additive: nothing
here touches an agy or Claude code path.

WHY THIS IS SO MUCH SMALLER THAN :mod:`sbx_omnigent.agy`
--------------------------------------------------------
agy needed a placeholder token, an sbx proxy header-swap on Google's
API hosts, a trusted auth box, and a refresh loop every ~30
minutes. Codex needs none of it: it reads its credentials from a plain
``auth.json``, so the file is injected directly and there is no wire
interception at all.

WHAT AN AGENT VM ACTUALLY HOLDS
-------------------------------
Only a short-lived, scoped ACCESS token. The refresh token — the thing
that can mint new credentials indefinitely — never leaves the host.

Dropping ``refresh_token`` outright is not an option: the field is
schema-required and Codex refuses the file with ``missing field
refresh_token``. So the same trick agy uses applies — a placeholder of
matching shape that is unmistakably inert. Verified against codex-cli
0.147.0: ``codex login status`` reports ``Logged in using ChatGPT`` and
a real turn completes, while the guest cannot refresh anything.

Measured on 2026-08-19, the access token's JWT lifetime is **240 hours**
(agy's is ~30 minutes), so there is deliberately NO refresh daemon here.
One injection covers a multi-day campaign, and expiry is handled by
:func:`preflight` refusing to start rather than by a background loop.

``codex login --with-access-token`` is NOT the injection path: piping a
ChatGPT OAuth access token into it fails with ``agent identity JWT
payload is not valid JSON``. It wants a different credential type.

SECRET HANDLING
---------------
The access token is a real secret, unlike agy's inert placeholder, so it
is never an argv element, never echoed, and never written to a host
temp file. It moves host -> guest over STDIN only (``sbx exec`` forwards
stdin), and lands at mode 0600 inside the VM.
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import re
import shutil
import subprocess
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from sbx_omnigent import agy

#: Harness ids that mean "this agent runs the Codex CLI". Mirrors
#: :data:`sbx_omnigent.agy.AGY_HARNESSES`; the launcher and swarm use it
#: to decide which credential a VM gets.
CODEX_HARNESSES: frozenset[str] = frozenset(
    {'codex-native', 'native-codex', 'codex'}
)

#: In-guest path to the credential file, relative to ``$HOME``. Codex
#: honours ``$CODEX_HOME``; the seed script resolves it the same way so
#: an image that sets it keeps working.
GUEST_AUTH_RELPATH = '.codex/auth.json'

#: The INERT refresh token every agent VM receives in place of the real
#: one. It is deliberately self-describing rather than random: anyone
#: who finds it in a VM (or a log) should see immediately that it is not
#: a credential. Length is padded to the real token's so any shape check
#: passes.
PLACEHOLDER_REFRESH_TOKEN_PREFIX = 'PLACEHOLDER-refresh-token-not-valid-'

#: Hosts a Codex VM needs outbound. Scoped to codex VMs, never opened
#: globally. ``chatgpt.com`` is deliberately absent: the policy engine
#: rejects it and a live turn proved it unnecessary.
CODEX_EGRESS: tuple[str, ...] = ('auth.openai.com', '*.openai.com')

#: Printed by the in-VM seed script on success.
SEED_OK_MARKER = '__omni_codex_seed_ok__'

#: Warn when the access token dies within this window. A campaign can
#: run for hours, and a token that expires mid-run fails every agent
#: turn after it — far more expensive than re-authenticating first.
EXPIRY_WARN_S = 6 * 60 * 60

#: What to tell a human whose credential is missing or expired. Codex's
#: default login wants a browser on localhost:1455; this is the headless
#: flow, which is what a server host actually has.
RELOGIN_HINT = 'codex login --device-auth'

#: Where the re-login runs, for a runner that runs sbx itself: its own
#: user holds the credential.
ON_THIS_HOST = 'on this host'

#: Where it runs for a runner of its own user: the sbx service's user,
#: who is the server's, holds the credential the VMs get.
AS_SERVICE_USER = "as the sbx service's user"


class CodexAuthError(Exception):
    """The host has no usable Codex credential."""


class CodexLoginRejected(CodexAuthError):
    """The Codex server refused an authenticated handshake."""


#: The flag that skips :func:`probe_login`, on ``omni-sbx-pipeline`` and
#: on ``omni-sbx-swarm start``. Named in the refusal, because the probe
#: cannot tell a rejected login from a network that blocks WebSockets.
SKIP_LOGIN_CHECK_FLAG = '--skip-codex-check'

#: Budget for ``codex doctor``. Its WebSocket check has a 15 s connect
#: timeout and the whole report took about 3 s on a healthy host.
DOCTOR_TIMEOUT_S = 60.0

#: The ``codex doctor --json`` layout this probe reads (codex 0.148.0).
_DOCTOR_SCHEMA = 1

#: The one doctor check that authenticates against the server.
_HANDSHAKE_CHECK = 'network.websocket_reachability'


def host_auth_path() -> Path:
    """
    Where the HOST keeps its Codex credentials.

    :returns: ``$CODEX_HOME/auth.json`` when set, else
        ``~/.codex/auth.json``.
    """
    home = os.environ.get('CODEX_HOME')
    root = Path(home) if home else Path.home() / '.codex'
    return root / 'auth.json'


def read_host_auth(path: Path | None = None) -> dict[str, object]:
    """
    Read and validate the host's ``auth.json``.

    :param path: Override for the credential file (tests).
    :returns: The parsed document.
    :raises CodexAuthError: If it is missing, unreadable, not JSON, or
        carries no access token.
    """
    fpath = path or host_auth_path()
    try:
        raw = fpath.read_text(encoding='utf-8')
    except OSError as exc:
        raise CodexAuthError(
            f'no Codex credential at {fpath}: {exc}'
        ) from exc
    try:
        doc = json.loads(raw)
    except ValueError as exc:
        raise CodexAuthError(f'{fpath} is not valid JSON: {exc}') from exc
    if not isinstance(doc, dict):
        raise CodexAuthError(f'{fpath} is not a JSON object')
    tokens = doc.get('tokens')
    if not isinstance(tokens, dict) or not tokens.get('access_token'):
        raise CodexAuthError(f'{fpath} carries no access token')
    return doc


def access_token_expiry(auth: dict[str, object]) -> datetime | None:
    """
    When the access token expires, from its own JWT ``exp`` claim.

    Decodes only the claims segment — the signature is never inspected
    and the token is never logged.

    :param auth: A parsed ``auth.json``.
    :returns: The expiry as an aware UTC datetime, or ``None`` when the
        token is not a JWT or carries no usable ``exp``.
    """
    tokens = auth.get('tokens')
    token = tokens.get('access_token') if isinstance(tokens, dict) else None
    if not isinstance(token, str) or token.count('.') != 2:
        return None
    claims_b64 = token.split('.')[1]
    claims_b64 += '=' * (-len(claims_b64) % 4)
    try:
        claims = json.loads(base64.urlsafe_b64decode(claims_b64))
        exp = claims['exp']
    except (ValueError, KeyError, binascii.Error, TypeError):
        return None
    if not isinstance(exp, (int, float)):
        return None
    return datetime.fromtimestamp(exp, tz=UTC)


def build_agent_payload(auth: dict[str, object]) -> str:
    """
    The ``auth.json`` an AGENT VM gets: real access token, inert
    refresh.

    :param auth: The host's parsed credential document.
    :returns: JSON to pipe into the guest over stdin.
    :raises CodexAuthError: If the document has no ``tokens`` object.
    """
    raw = auth.get('tokens')
    if not isinstance(raw, dict):
        # read_host_auth refuses such a document; never build a VM's
        # credential from one.
        raise CodexAuthError('the Codex credential has no "tokens" object')
    tokens = dict(raw)
    real = tokens.get('refresh_token')
    pad = (
        max(0, len(real) - len(PLACEHOLDER_REFRESH_TOKEN_PREFIX))
        if isinstance(real, str)
        else 0
    )
    tokens['refresh_token'] = PLACEHOLDER_REFRESH_TOKEN_PREFIX + ('x' * pad)
    return json.dumps({**auth, 'tokens': tokens})


def build_seed_script() -> str:
    """
    The in-VM program that installs the credential, reading it on STDIN.

    Deliberately not a script literal the way agy's placeholder seed is:
    this payload is a REAL access token, so it must never appear in
    argv, where ``ps`` would show it.

    :returns: A ``python3 -c`` program.
    """
    return (
        'import json, os, sys, pathlib\n'
        'payload = sys.stdin.read()\n'
        'json.loads(payload)  # fail before writing a malformed file\n'
        "root = os.environ.get('CODEX_HOME') or "
        "os.path.join(os.path.expanduser('~'), '.codex')\n"
        'p = pathlib.Path(root)\n'
        'p.mkdir(parents=True, exist_ok=True)\n'
        "f = p / 'auth.json'\n"
        "f.write_text(payload, encoding='utf-8')\n"
        'os.chmod(f, 0o600)\n'
        f"print({SEED_OK_MARKER!r})\n"
    )


def preflight(
    *,
    path: Path | None = None,
    now: datetime | None = None,
    warn_within_s: float = EXPIRY_WARN_S,
) -> str | None:
    """
    Check the host credential BEFORE any microVM is provisioned.

    There is no refresh daemon by design (240-hour tokens), so expiry is
    handled here instead — and it is handled before provisioning
    specifically so a campaign never burns VMs discovering the problem
    mid-run. Mirrors the agy preflight's contract.

    Two outcomes, agreed 2026-08-19:

    * missing or expired -> REFUSE, naming the exact remedy
    * expiring within *warn_within_s* -> WARN and continue, so a long
      run is not started on a credential that will die partway through

    :param path: Override for the credential file (tests).
    :param now: Override for the clock (tests).
    :param warn_within_s: Warn when less than this remains.
    :returns: A warning line, or ``None`` when the credential is
        comfortably valid.
    :raises CodexAuthError: If there is no usable credential. The
        message always names :data:`RELOGIN_HINT`.
    """
    try:
        auth = read_host_auth(path)
    except CodexAuthError as exc:
        raise CodexAuthError(f'{exc}\n{relogin(ON_THIS_HOST)}') from exc
    return judge_expiry(
        access_token_expiry(auth), now=now, warn_within_s=warn_within_s
    )


def relogin(where: str) -> str:
    """
    The remedy for a missing, expired or rejected credential.

    :param where: Who runs it: :data:`ON_THIS_HOST` or
        :data:`AS_SERVICE_USER`.
    :returns: The lines naming :data:`RELOGIN_HINT`.
    """
    return f'Re-authenticate {where} with:\n  {RELOGIN_HINT}'


def judge_expiry(
    expires_at: datetime | None,
    *,
    now: datetime | None = None,
    warn_within_s: float = EXPIRY_WARN_S,
    where: str = ON_THIS_HOST,
) -> str | None:
    """
    Refuse an expired access token, and warn of one expiring soon.

    Apart from reading the credential, so a runner of its own user can
    judge the expiry the sbx service reads from its user's credential.

    :param expires_at: When the access token expires; ``None`` when it
        cannot be read.
    :param now: Override for the clock (tests).
    :param warn_within_s: Warn when less than this remains.
    :param where: Who re-authenticates (see :func:`relogin`).
    :returns: A warning line, or ``None`` when the token is comfortably
        valid.
    :raises CodexAuthError: If the token has expired.
    """
    if expires_at is None:
        # Not a JWT, or no `exp`. Do not invent an expiry and do not
        # refuse a credential that may well work — say so and continue.
        return (
            'codex: could not read an expiry from the access token; '
            'proceeding without an expiry check'
        )

    moment = now or datetime.now(tz=UTC)
    remaining = (expires_at - moment).total_seconds()
    if remaining <= 0:
        raise CodexAuthError(
            f'the Codex access token expired at '
            f'{expires_at:%Y-%m-%d %H:%M:%S} UTC.\n{relogin(where)}'
        )
    if remaining <= warn_within_s:
        return (
            f'codex: the access token expires in '
            f'{remaining / 3600:.1f}h ({expires_at:%Y-%m-%d %H:%M:%S} '
            f'UTC) — a long run will fail partway through. Re-'
            f'authenticate {where} first with:  {RELOGIN_HINT}'
        )
    return None


def probe_login(
    *,
    run: Callable[..., subprocess.CompletedProcess[str]] | None = None,
    which: Callable[[str], str | None] = shutil.which,
    timeout_s: float = DOCTOR_TIMEOUT_S,
) -> str | None:
    """
    Check the host's Codex login against the server, before any VM.

    :func:`preflight` reads the access token's ``exp`` and cannot see a
    login the server has already rejected. On 2026-09-14 the refresh
    token had expired, and both that check and ``codex login status``
    said all was well (#26).

    ``codex doctor`` is the only command found that authenticates
    without spending a turn: its WebSocket handshake check succeeded
    with a live login and failed with made-up tokens, while its
    ``auth.credentials`` check passed both. It redacts the handshake's
    reason, so a network that blocks WebSockets fails the same way;
    the refusal therefore names :data:`SKIP_LOGIN_CHECK_FLAG` as well
    as the re-login command.

    When the probe itself cannot answer (no ``codex``, a hang, a report
    it cannot read), the run goes ahead with a warning. The report is
    never included in any message.

    :param run: Subprocess runner; ``None`` means ``subprocess.run``,
        looked up at call time so tests can patch it.
    :param which: ``shutil.which``-alike (injected in tests).
    :param timeout_s: Budget for ``codex doctor``.
    :returns: A warning when the login could not be checked, else
        ``None``.
    :raises CodexLoginRejected: If the handshake failed.
    """
    if which('codex') is None:
        return (
            'codex: the `codex` CLI was not found on PATH, so the login '
            'was not checked against the server'
        )
    call = run if run is not None else subprocess.run
    try:
        proc = call(
            ['codex', 'doctor', '--json'],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=timeout_s,
        )
    except subprocess.TimeoutExpired:
        return (
            f'codex: `codex doctor` did not finish within '
            f'{timeout_s:.0f} s, so the login was not checked against '
            f'the server'
        )
    except OSError as exc:
        return (
            f'codex: `codex doctor` could not run ({exc.strerror or exc}), '
            f'so the login was not checked against the server'
        )
    status = _handshake_status(proc.stdout or '')
    if status in ('warning', 'error', 'fail', 'failed'):
        raise CodexLoginRejected(rejected(ON_THIS_HOST))
    if status == 'ok':
        return None
    return (
        f'codex: `codex doctor` gave no usable answer ({status}), so the '
        f'login was not checked against the server'
    )


def rejected(where: str) -> str:
    """
    Why a login whose handshake failed is refused, and what to do.

    :param where: Who re-authenticates (see :func:`relogin`).
    :returns: The message.
    """
    return (
        'the Codex server would not complete an authenticated '
        'handshake (`codex doctor`: WebSocket check failed). '
        'Either the login was rejected (an expired refresh token '
        'looks fine to `codex login status` and to the access '
        "token's expiry), or this network blocks WebSockets.\n"
        f'{relogin(where)}\n'
        f'If Codex works here and only WebSockets are blocked, pass '
        f'{SKIP_LOGIN_CHECK_FLAG}.'
    )


def _handshake_status(report: str) -> str:
    """
    The WebSocket handshake check's status in a ``codex doctor`` report.

    :param report: The ``--json`` output.
    :returns: The check's status (``"ok"``, ``"warning"``, ...), or a
        short reason the report could not be read, for a warning.
    """
    try:
        doc = json.loads(report)
    except ValueError:
        return 'its output was not JSON'
    if not isinstance(doc, dict):
        return 'its report was not an object'
    if doc.get('schemaVersion') != _DOCTOR_SCHEMA:
        return f'unknown report schema {doc.get("schemaVersion")!r}'
    checks = doc.get('checks')
    check = checks.get(_HANDSHAKE_CHECK) if isinstance(checks, dict) else None
    status = check.get('status') if isinstance(check, dict) else None
    if not isinstance(status, str):
        return 'its report has no WebSocket check'
    if status in ('ok', 'warning', 'error', 'fail', 'failed'):
        return status
    return f'unknown WebSocket check status {status!r}'


#: A bare JWT (three base64url segments). The seeded payload is JSON, so
#: :func:`sbx_omnigent.agy.detail` already masks its ``"access_token":
#: "..."`` form — but a guest traceback can echo the token on its own,
#: unquoted, and that shape needs its own rule.
_JWT_RE = re.compile(
    r'\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}'
)


def redact(text: str) -> str:
    """
    Mask Codex secrets in captured output before it reaches a log.

    Composes with :func:`sbx_omnigent.agy.detail`, which already handles
    the JSON ``"access_token"``/``"refresh_token"`` forms and bounds the
    length; this adds the bare-JWT shape a guest traceback can print.

    :param text: Raw captured output.
    :returns: Text safe to surface in an error message.
    """
    return agy.detail(_JWT_RE.sub('<jwt-redacted>', text))
