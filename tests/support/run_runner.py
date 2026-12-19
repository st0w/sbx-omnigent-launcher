"""``scripts/run-runner.sh`` under ``/bin/sh``, with a fake runner."""

from __future__ import annotations

import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

_SCRIPT = Path('scripts/run-runner.sh')

_FAKE_PYTHON = '#!/bin/sh\nprintf \'%s\\n\' "$@" > "$OMNI_TEST_ARGV"\n'


class ScriptTest(unittest.TestCase):
    """
    Runs ``scripts/run-runner.sh`` with a full environment.

    ``OMNI_LAUNCHER_PY`` points at a fake interpreter that records its
    arguments, so nothing here starts the runner.
    """

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        python = self.tmp / 'python'
        python.write_text(_FAKE_PYTHON)
        python.chmod(stat.S_IRWXU)
        self.argv_file = self.tmp / 'argv'
        self.env = {
            'PATH': os.environ.get('PATH', '/usr/bin:/bin'),
            'OMNI_TEST_ARGV': str(self.argv_file),
            'OMNI_PIPELINE': '/repos/demo/omnigent/pipeline.live.yaml',
            'OMNI_PUBLISH_REPO': 'https://github.com/org/demo',
            'OMNI_LAUNCHER_PY': str(python),
            'OMNI_CANONICAL_ROOT': '/srv/canonical',
            'OMNI_WORKTREE_ROOT': '/srv/worktrees',
            'OMNI_SERVER': 'http://127.0.0.1:6767',
            'OMNI_LOGIN_HOME': '/var/lib/omni/runner-login',
            'OMNI_SHARE_WITH': 'alice',
            'PUBLISH_TOKEN_CMD': '/usr/bin/cat /etc/token',
        }

    def run_script(
        self, *args: str, **env: str | None
    ) -> subprocess.CompletedProcess[str]:
        merged = dict(self.env)
        for name, value in env.items():
            if value is None:
                merged.pop(name, None)
            else:
                merged[name] = value
        return subprocess.run(
            ['/bin/sh', str(_SCRIPT), *args],
            env=merged, capture_output=True, text=True, check=False,
            timeout=30,
        )

    def runner_argv(self) -> list[str]:
        return self.argv_file.read_text().splitlines()
