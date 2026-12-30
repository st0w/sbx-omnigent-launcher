"""
Host-side git worktree lifecycle for collaborative swarms.

The *trusted plane* plumbing a per-swarm coordinator drives (via
``sys_os_shell``) to feed the sandbox mount path built in
:mod:`sbx_omnigent.launcher`. Nothing here runs inside a microVM.

Topology (see ``docs/COLLABORATIVE_SWARM_DESIGN.md``):

- a **canonical bare mirror** of the GitHub repo lives under
  ``canonical_root`` and is only ever refreshed *from* GitHub
  (``clone --mirror`` once, ``fetch --prune`` after) — never pushed to,
  so it can't prune a task branch that hasn't reached GitHub yet;
- each swarm gets a **standalone clone** under ``worktree_root`` on
  branch ``task/<swarm_id>``, cheap and hardlinked from the mirror;
- **publish** pushes ``task/<swarm_id>`` straight from the worktree to
  GitHub (WIP stays local until then) and opens a *draft* PR — the
  human reviews and merges.
"""

from __future__ import annotations

import os
import shutil
from typing import TYPE_CHECKING

import click

from sbx_omnigent.clone_excludes import exclude_leftovers
from sbx_omnigent.github_commands import github_slug, pr_create_command
from sbx_omnigent.mirrors import ensure_mirror, on_github, repo_key
from sbx_omnigent.safe_names import validate_name

if TYPE_CHECKING:
    from collections.abc import Callable

#: Branch prefix for a swarm's work. Publish only ever pushes a ref
#: under this prefix — never the base/default branch.
_TASK_BRANCH_PREFIX = 'task/'


class SwarmWorktrees:
    """
    Canonical mirror + per-swarm worktree lifecycle.

    :param canonical_root: Host dir holding ``<name>.git`` bare mirrors.
    :param worktree_root: Host dir holding per-swarm worktrees; MUST
        equal the server's ``sandbox.sbx.worktree_root`` so the launcher
        can bind-mount them.
    :param default_branch: Base branch cut from and merged into
        (e.g. ``"main"``).
    :param run: Command runner, called as ``run(cmd)``.
    :param run_publish: Runs a push or ``gh`` argv as the publish
        identity; see
        :meth:`~sbx_omnigent.publish_auth.PublishIdentity.run_publish`.
    """

    def __init__(
        self,
        *,
        canonical_root: str,
        worktree_root: str,
        default_branch: str,
        run: Callable[..., str],
        run_publish: Callable[[list[str]], str],
    ) -> None:
        self._canonical_root = canonical_root
        self._worktree_root = worktree_root
        self._default_branch = default_branch
        self._run = run
        self._run_publish = run_publish

    def branch_for(self, swarm_id: str) -> str:
        """:returns: The task branch name, e.g. ``"task/swarm-a"``."""
        return f'{_TASK_BRANCH_PREFIX}{validate_name(swarm_id, "swarm id")}'

    def canonical_path(self, repo_url: str) -> str:
        """:returns: The bare mirror path for *repo_url*."""
        return os.path.join(
            self._canonical_root, f'{repo_key(repo_url)}.git'
        )

    def worktree_path(self, swarm_id: str) -> str:
        """:returns: The worktree path for *swarm_id* (validated)."""
        return os.path.join(
            self._worktree_root, validate_name(swarm_id, 'swarm id')
        )

    def ensure_canonical(self, repo_url: str) -> str:
        """
        Create-or-refresh the canonical bare mirror of *repo_url*.

        A repository on GitHub is reached with the publish identity
        (the publish identity); see :mod:`sbx_omnigent.mirrors`.

        :param repo_url: The repository: a URL or a local path.
        :returns: The canonical mirror path.
        :raises click.ClickException: If the mirror is another
            repository's, or a git command fails.
        """
        path = self.canonical_path(repo_url)
        ensure_mirror(
            path, repo_url, local=self._run,
            remote=self._run_publish if on_github(repo_url) else self._run,
        )
        return path

    def create_swarm_worktree(
        self,
        swarm_id: str,
        repo_url: str,
        base_branch: str | None = None,
    ) -> str:
        """
        Cut a fresh worktree for *swarm_id* on ``task/<swarm_id>``.

        Refreshes the mirror, then clones it locally (hardlinked, no
        checkout) and creates the task branch off the base branch.

        :param swarm_id: Swarm identifier (also the directory + branch
            component).
        :param repo_url: The GitHub repo URL.
        :param base_branch: Branch to cut from; ``None`` uses the
            manager's default branch.
        :returns: The absolute worktree path.
        :raises click.ClickException: If it already exists or a git
            command fails.
        """
        swarm_id = validate_name(swarm_id, 'swarm id')
        canonical = self.ensure_canonical(repo_url)
        worktree = self.worktree_path(swarm_id)
        if os.path.exists(worktree):
            raise click.ClickException(f'worktree already exists: {worktree}')
        base = base_branch or self._default_branch
        os.makedirs(self._worktree_root, exist_ok=True)
        # --no-checkout: create the task branch off origin/<base>
        # ourselves, so we never depend on the mirror's HEAD.
        self._run(['git', 'clone', '--no-checkout', canonical, worktree])
        self._run(
            [
                'git',
                '-C',
                worktree,
                'checkout',
                '-b',
                self.branch_for(swarm_id),
                f'origin/{base}',
            ]
        )
        exclude_leftovers(worktree)
        return worktree

    def commit_worktree(
        self,
        swarm_id: str,
        *,
        message: str,
        author: str | None = None,
        committer_name: str = 'swarm-coordinator',
        committer_email: str = 'swarm@localhost',
    ) -> bool:
        """
        Stage and commit the worktree's current state (trusted plane).

        The coder only edits files in its ``rw`` mount; the trusted
        plane (this, on the host) turns the approved working tree into a
        commit. That keeps ALL git in the trusted plane — the untrusted
        coder VM needs no git write capability — and it is reliable code
        rather than an agent instruction. Authorship can still be
        attributed to the coder via *author* while the committer stays
        the coordinator identity.

        :param swarm_id: Swarm identifier.
        :param message: Commit message.
        :param author: Optional ``"Name <email>"`` recorded as the
            commit AUTHOR (e.g. the coder), or ``None`` to use the
            committer identity for both.
        :param committer_name: Committer name recorded on the commit.
        :param committer_email: Committer email recorded on the commit.
        :returns: ``True`` if a commit was created, ``False`` if the
            worktree had nothing to commit (clean tree).
        :raises click.ClickException: On a missing worktree or a failed
            git command.
        """
        swarm_id = validate_name(swarm_id, 'swarm id')
        worktree = self.worktree_path(swarm_id)
        if not os.path.isdir(worktree):
            raise click.ClickException(
                f'no worktree for swarm {swarm_id!r}: {worktree}'
            )
        # Nothing staged AND nothing unstaged/untracked → clean tree.
        status = self._run(['git', '-C', worktree, 'status', '--porcelain'])
        if not status.strip():
            return False
        self._run(['git', '-C', worktree, 'add', '-A'])
        cmd = [
            'git',
            '-C',
            worktree,
            '-c',
            f'user.name={committer_name}',
            '-c',
            f'user.email={committer_email}',
            'commit',
            '-m',
            message,
        ]
        if author is not None:
            cmd += ['--author', author]
        self._run(cmd)
        return True

    def publish_swarm(
        self,
        swarm_id: str,
        repo_url: str,
        *,
        title: str,
        body: str,
        base_branch: str | None = None,
        draft: bool = True,
        open_pr: bool = True,
    ) -> str:
        """
        Push the swarm's approved task branch to *repo_url*.

        Both modes push ``task/<swarm>`` straight from the worktree with
        an explicit ``src:dst`` refspec (only that branch moves — never
        the base). Then, depending on *open_pr*:

        - **GitHub mode** (``open_pr=True``): ``gh pr create`` opens a
          draft PR against *repo_url*'s GitHub slug for the human to
          review and merge. *repo_url* must be a GitHub URL.
        - **Local mode** (``open_pr=False``): stop after the push — no
          ``gh``, no network beyond the push itself. *repo_url* is any
          git remote (typically a local path), and the human merges
          ``task/<swarm>`` there when ready. Use this to keep everything
          local / off GitHub.

        :param swarm_id: Swarm identifier.
        :param repo_url: Push target — a GitHub URL (``open_pr=True``),
            or any git remote / local path (``open_pr=False``).
        :param title: PR title (GitHub mode).
        :param body: PR body (GitHub mode).
        :param base_branch: PR base; ``None`` uses the default branch.
        :param draft: Open the PR as a draft (GitHub mode; default
            ``True``).
        :param open_pr: Open a GitHub draft PR after the push. ``False``
            = local mode (push only).
        :returns: The PR URL (GitHub mode), or a human-readable summary
            of the pushed branch (local mode).
        :raises click.ClickException: On a missing worktree, a base ==
            task collision, or a failed command.
        """
        swarm_id = validate_name(swarm_id, 'swarm id')
        worktree = self.worktree_path(swarm_id)
        if not os.path.isdir(worktree):
            raise click.ClickException(
                f'no worktree for swarm {swarm_id!r}: {worktree}'
            )
        branch = self.branch_for(swarm_id)
        base = base_branch or self._default_branch
        # Defense in depth: never push onto the base branch.
        if branch == base or not branch.startswith(_TASK_BRANCH_PREFIX):
            raise click.ClickException(
                f'refusing to publish branch {branch!r} onto base {base!r}'
            )
        self._run_publish(
            [
                'git',
                '-C',
                worktree,
                'push',
                repo_url,
                f'{branch}:{branch}',
            ]
        )
        if not open_pr:
            # Local mode: the reviewed branch now lives in repo_url; the
            # human merges it there. No GitHub, no gh.
            return (
                f'Pushed {branch} to {repo_url}. Review and merge it '
                f'into {base} when ready (e.g. `git merge {branch}`).'
            )
        cmd = pr_create_command(
            github_slug(repo_url),
            head=branch,
            base=base,
            title=title,
            body=body,
            draft=draft,
        )
        return self._run_publish(cmd).strip()

    def dispose_swarm(self, swarm_id: str) -> None:
        """
        Remove a swarm's worktree (its branch lives on the remote).

        Only paths that resolve strictly under ``worktree_root`` are
        removed, so a crafted id can never delete elsewhere.

        :param swarm_id: Swarm identifier.
        :raises click.ClickException: If the resolved path escapes the
            root.
        """
        worktree = self.worktree_path(swarm_id)
        root = os.path.realpath(self._worktree_root)
        real = os.path.realpath(worktree)
        if real != worktree and not real.startswith(root + os.sep):
            # A symlinked worktree entry resolving outside the root.
            raise click.ClickException(
                f'refusing to remove {worktree!r}: resolves outside {root!r}'
            )
        if os.path.isdir(worktree):
            shutil.rmtree(worktree)
