"""A campaign and a fake worktree manager for decisions-ledger tests."""

from __future__ import annotations

import threading
from pathlib import Path
from unittest import mock

import click

from sbx_omnigent.pipeline.load import load_pipeline
from sbx_omnigent.pipeline.model import Subtask
from sbx_omnigent.runner.context import RunContext
from sbx_omnigent.runner.ledger import DecisionLedger

CAMPAIGN = """\
name: mods
repo: ./proj
publish: local
task: |
  the shared project brief
subtasks:
  - {id: m0, title: contracts and core}
  - {id: m1, title: storage and schema}
agents:
  build: {template: coder, model: claude-sonnet-5}
stages:
  - {id: build, run: build, write: true}
"""

#: The modules :data:`CAMPAIGN` declares.
SUBTASKS = (
    Subtask(id='m0', title='contracts and core'),
    Subtask(id='m1', title='storage and schema'),
)


class FakeWorktrees:
    """The worktree-manager calls the ledger makes."""

    def __init__(self) -> None:
        self.files: dict[str, str] = {}
        self.refuse = False
        self.written: list[tuple[str, str, str]] = []
        self.commits: list[tuple[str, str, str, str]] = []

    def read_tracked_file(self, worktree: str, path: str) -> str | None:
        # The real contract: None for a file that does not exist, and
        # an exception only for a path that is not allowed.
        if self.refuse:
            raise click.ClickException(f'{path}: escapes the worktree')
        return self.files.get(path)

    def node_worktree_path(self, run_id: str, node_id: str) -> str:
        return f'/w/{run_id}/{node_id}'

    def write_tracked_file(self, worktree: str, path: str, text: str) -> None:
        self.written.append((worktree, path, text))

    def commit_node(
        self, run_id: str, node_id: str, *, message: str, author: str,
    ) -> None:
        self.commits.append((run_id, node_id, message, author))


def make_ledger(
    root: Path, worktrees: FakeWorktrees, text: str = CAMPAIGN
) -> DecisionLedger:
    """
    A ledger for a run of the pipeline *text* describes.

    :param root: A temporary directory to write the pipeline file in.
    :param worktrees: The fake the ledger reads and writes through.
    :param text: The pipeline file.
    :returns: The ledger, empty.
    """
    path = root / 'pipeline.yaml'
    path.write_text(text, encoding='utf-8')
    return DecisionLedger(RunContext(
        config=load_pipeline(path),
        worktrees=worktrees,
        sessions=mock.Mock(),
        run_id='r1',
        nodes={},
        stage_by_id={},
        lock=threading.RLock(),
        max_rounds=3,
    ))
