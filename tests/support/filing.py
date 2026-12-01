"""Filing fixtures: a fake tracker, and a filer wired to it."""

from __future__ import annotations

import shutil
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import click

from sbx_omnigent.pipeline.load import load_pipeline
from sbx_omnigent.pipeline.model import _iter_stages
from sbx_omnigent.runner.context import RunContext
from sbx_omnigent.runner.filing import FindingFiler
from sbx_omnigent.runner.records.reviews import ReviewRecord
from sbx_omnigent.runner.triage import FindingTriage
from sbx_omnigent.tracked_issues import TrackedIssue

PIPELINE = """\
name: demo
repo: https://github.com/org/proj.git
base_branch: main
publish: {mode}
task: |
  add parse_ports
agents:
  build: {{template: coder, model: claude-sonnet-5}}
  sec: {{template: security-reviewer, model: claude-sonnet-5}}
stages:
  - {{id: build, run: build, write: true}}
  - {{id: review, run: [sec], needs: [build], gate: consensus,
      on_block: build}}
  - {{id: scan, run: sec, scans: build, needs: [review], on_block: build}}
image:
  from: ghcr.io/omnigent-ai/omnigent-host:v0.20.0
  setup: apt-get install -y jq
  claude_plugins: [claude-security@claude-plugins-official]
"""

REPORT = (
    'The parser accepts a negative port in src/ports.rs:40 and the '
    'range check is skipped entirely.\n\nVERDICT: BLOCKING'
)


def tracked(body: str) -> TrackedIssue:
    """:returns: An issue the tracker lists, carrying *body*."""
    return TrackedIssue(url='', title='', body=body)


class FakeTracker:
    """The worktree-manager calls filing makes, per their contracts."""

    def __init__(self) -> None:
        #: Issues already on the tracker; each one filed joins them.
        self.tracked: list[TrackedIssue] = []
        self.readable = True
        self.issues: list[tuple[str, str, tuple[str, ...]]] = []
        self.create_ok = True
        self.label_calls = 0
        self.files: dict[str, str] = {}
        self.written: list[tuple[str, str, str]] = []
        self.commits: list[str] = []

    def list_issues(self, repo: str) -> list[TrackedIssue] | None:
        return list(self.tracked) if self.readable else None

    def create_issue(self, repo, *, title, body, labels=()):
        self.issues.append((title, body, tuple(labels)))
        if not self.create_ok:
            return None
        url = f'https://github.com/org/proj/issues/{len(self.issues)}'
        self.tracked.append(TrackedIssue(url=url, title=title, body=body))
        return url

    def ensure_labels(self, repo, labels) -> bool:
        self.label_calls += 1
        return True

    def node_worktree_path(self, run_id: str, node_id: str) -> str:
        return f'/w/{node_id}'

    def read_tracked_file(self, worktree: str, path: str) -> str | None:
        return self.files.get(path)

    def write_tracked_file(self, worktree: str, path: str, text: str):
        self.written.append((worktree, path, text))

    def commit_node(self, run_id, node_id, *, message, author=None):
        self.commits.append(message)
        return 'a' * 40


def vote(stage: str = 'review', **kw: object) -> ReviewRecord:
    fields: dict[str, object] = {
        'chunk': 'm0', 'stage': stage, 'reviewer': 'sec', 'round_no': 1,
        'verdict': 'APPROVED', 'target': 'build',
    }
    fields.update(kw)
    return ReviewRecord(**fields)


class FilingTest(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        echo = mock.patch.object(click, 'echo')
        echo.start()
        self.addCleanup(echo.stop)
        self.wt = FakeTracker()
        self.reviews: list[ReviewRecord] = []

    def filer(self, mode: str = 'pr', run_id: str = 'r1') -> FindingFiler:
        path = self.root / 'pipeline.yaml'
        path.write_text(PIPELINE.format(mode=mode), encoding='utf-8')
        cfg = load_pipeline(path)
        ctx = RunContext(
            config=cfg, worktrees=self.wt, sessions=mock.Mock(), run_id=run_id,
            nodes={},
            stage_by_id={s.id: s for s in _iter_stages(cfg.stages)},
            lock=threading.RLock(), max_rounds=3,
        )
        self.triage = FindingTriage(chunk_reviews=lambda: self.reviews)
        return FindingFiler(
            ctx, publish_repo='https://github.com/org/proj',
            triage=self.triage, chunk_reviews=lambda: self.reviews,
        )

    def finding(self, *texts: str, **kw: object) -> ReviewRecord:
        rec = vote(findings=texts, defects=texts, **kw)
        self.reviews.append(rec)
        return rec
