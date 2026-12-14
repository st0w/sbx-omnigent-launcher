"""
A Claude Code hook that refuses Bash commands which change git state.

An agent's human runs every git write in the agent's checkout; the
agent only reads. Claude Code runs this hook before every Bash command
when the host's managed settings name it (see
``deploy/host/managed-settings.json``), and the hook denies a command
that would write. It is a guard against accidents, not a sandbox: git
driven from inside another interpreter is not seen.

The hook runs under the system's Python with ``-I``, outside any
virtual environment, so every module here uses the standard library
only. :mod:`sbx_omnigent.git_guard.hook` is the entry point.
"""
