"""A fake command runner for the verification gate's ``sbx`` calls."""

from __future__ import annotations

from sbx_omnigent.verify import _SETUP_MARKER


class FakeProc:
    """A stand-in for ``subprocess.CompletedProcess``."""

    def __init__(self, returncode=0, stdout='', stderr=''):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


class FakeRunner:
    """
    Records argv per call and replays queued results (or an OK).

    An ``exec`` result gets the setup marker prepended, because the real
    script always echoes it once the prologue succeeds. Pass
    *emit_marker=False* to model a prologue that died before reaching
    the project's command.
    """

    def __init__(self, results=None, raises=None, *, emit_marker=True):
        self._results = list(results or [])
        self._raises = list(raises or [])
        self._emit_marker = emit_marker
        self.calls: list[list[str]] = []

    def __call__(self, command, *, timeout=None):
        self.calls.append(list(command))
        if self._raises:
            exc = self._raises.pop(0)
            if exc is not None:
                raise exc
        proc = self._results.pop(0) if self._results else FakeProc(0)
        if command[1] == 'exec' and self._emit_marker:
            return FakeProc(
                proc.returncode,
                f'{_SETUP_MARKER}\n{proc.stdout}',
                proc.stderr,
            )
        return proc

    def verbs(self) -> list[str]:
        """The sbx subcommand of each call, in order."""
        return [c[1] for c in self.calls]
