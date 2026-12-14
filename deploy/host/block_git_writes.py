#!/usr/bin/python3
"""
Claude Code's git-write hook, installed beside the code it runs.

The code is :mod:`sbx_omnigent.git_guard`; this script only finds it.
Install both under ``/etc/claude-code/hooks``, owned by root, so an
agent cannot change them::

    /etc/claude-code/hooks/block_git_writes.py
    /etc/claude-code/hooks/sbx_omnigent/__init__.py
    /etc/claude-code/hooks/sbx_omnigent/git_guard/*.py

Managed settings run it as ``/usr/bin/python3 -I``: isolated, so
nothing the agent can write (its own site-packages, ``PYTHON*``
variables, the current folder) loads into the hook. Isolation also
leaves this script's folder off the import path, so it adds that
folder itself, as it is named: not resolved, since a link to a
checkout would point away from the package.
"""

from __future__ import annotations

import importlib
import os
import sys


def run() -> int:
    """
    Load the hook from beside this script and answer one request.

    :returns: The hook's exit code.
    """
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    hook = importlib.import_module('sbx_omnigent.git_guard.hook')
    code: int = hook.main(sys.stdin, sys.stdout, sys.stderr)
    return code


if __name__ == '__main__':
    sys.exit(run())
