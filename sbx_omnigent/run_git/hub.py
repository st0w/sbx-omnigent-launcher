"""
A run's hub clone, and what its branches hold.

The hub is the authority: downstream nodes seed from it, the judge
clones it, the no-op guard diffs it, and publish pushes from it.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import click

from sbx_omnigent.safe_names import validate_name

if TYPE_CHECKING:
    from collections.abc import Callable

    from sbx_omnigent.run_git.files import RunFiles


class RunHub:
    """
    Creates a run's hub and answers questions about its branches.

    :param run: Command runner, called as ``run(cmd)``.
    :param files: The run's paths.
    :param ensure_canonical: Creates or refreshes a repository's
        canonical mirror and returns its path.
    """

    def __init__(
        self,
        *,
        run: Callable[..., str],
        files: RunFiles,
        ensure_canonical: Callable[[str], str],
    ) -> None:
        self._run = run
        self._files = files
        self._ensure_canonical = ensure_canonical

    def create_run(
        self,
        run_id: str,
        repo_url: str,
        *,
        base_branch: str | None = None,
        reuse: bool = False,
    ) -> str:
        """
        Create a run's shared hub clone from the canonical mirror.

        The hub aggregates every node branch: each node is a standalone
        clone of THIS hub and pushes its branch back here, so branch
        inheritance, judge comparison, and publish all resolve against
        one repo — while every node still gets its own isolated,
        self-contained working tree.

        :param run_id: Pipeline run id (dir + branch component).
        :param repo_url: Repo URL/path to mirror + clone.
        :param base_branch: Unused today; reserved so callers can record
            a non-default base. Nodes pass their own base at cut time.
        :param reuse: Resume into an EXISTING run's hub instead of
            refusing. The hub is the durable record of what the earlier
            attempt achieved, so it is reused, never re-cloned.
        :returns: The shared hub clone path.
        :raises click.ClickException: If the run exists (and *reuse* is
            unset), if resuming a run with no hub, or if git fails.
        """
        run_id = validate_name(run_id, 'run id')
        rdir = self._files.run_dir(run_id)
        if reuse:
            # Resuming: the hub already aggregates every branch the
            # earlier attempt committed, and re-cloning would throw
            # exactly the work we are resuming onto.
            repo = self._files.run_repo(run_id)
            if not os.path.isdir(repo):
                raise click.ClickException(
                    f'cannot resume run {run_id!r}: no hub clone at {repo}'
                )
            return repo
        canonical = self._ensure_canonical(repo_url)
        if os.path.exists(rdir):
            raise click.ClickException(f'run already exists: {rdir}')
        os.makedirs(self._files.nodes_dir(run_id), exist_ok=True)
        repo = self._files.run_repo(run_id)
        # --no-checkout: the hub needs no working tree of its own; it
        # only holds refs. Node clones + branch pushes flow through it.
        self._run(['git', 'clone', '--no-checkout', canonical, repo])
        return repo

    def node_branch(self, run_id: str, node_id: str) -> str:
        """:returns: A node's branch, e.g. ``pl/<run>/<node>``."""
        return (
            f'pl/{validate_name(run_id, "run id")}/'
            f'{validate_name(node_id, "node id")}'
        )

    def hub_branch_tip(self, run_id: str, node_id: str) -> str | None:
        """
        The commit a node's branch points at ON THE HUB.

        The hub is the authority: downstream nodes seed from it, the
        judge clones it, the no-op guard diffs it, and publish pushes
        from it. A node's own clone can be AHEAD of it (see
        :meth:`~sbx_omnigent.run_git.node_clones.NodeClones.commit_node`),
        so "what did the agent do" and "what will anyone else see" are
        different questions — this answers the second.

        :param run_id: Pipeline run id.
        :param node_id: The node whose branch to resolve.
        :returns: The commit sha, or ``None`` when the hub has no such
            branch yet.
        """
        try:
            out = self._run(
                [
                    'git', '-C', self._files.run_repo(run_id), 'rev-parse',
                    '--verify', '--quiet',
                    self.node_branch(run_id, node_id),
                ]
            )
        except click.ClickException:
            return None
        return out.strip() or None

    def hub_ref_tip(self, run_id: str, ref: str) -> str | None:
        """
        The commit a branch that is not a node's points at ON THE HUB.

        :param run_id: Pipeline run id.
        :param ref: A branch name on the hub, e.g. the base branch.
        :returns: The commit sha, or ``None`` when it does not resolve.
        """
        if ref.startswith('-'):
            return None
        try:
            out = self._run(
                [
                    'git', '-C', self._files.run_repo(run_id), 'rev-parse',
                    '--verify', '--quiet', f'{ref}^{{commit}}',
                ]
            )
        except click.ClickException:
            return None
        return out.strip() or None

    def branch_contains(
        self, run_id: str, node_id: str, *, ancestor: str
    ) -> bool:
        """
        Whether a node's hub branch already holds another node's tip.

        The question behind "was this writer built against the frozen
        contract": a candidate whose branch does not contain the tests
        node's commit implements a different contract, however good its
        code is.

        Answered in the HUB, which is the authority every other
        consumer reads — a node's own clone can be ahead of it.

        FALSE when the answer cannot be established: a missing branch,
        an unreadable run, a git error. "Unknown" must never read as
        "the contract is present", because the whole point is to
        refuse on the strength of a positive check.

        :param run_id: Pipeline run id.
        :param node_id: The node whose branch is inspected.
        :param ancestor: The node whose tip must be contained.
        :returns: Whether *ancestor*'s tip is reachable from *node_id*.
        """
        repo = self._files.run_repo(run_id)
        if not os.path.isdir(repo):
            return False
        try:
            self._run([
                'git', '-C', repo, 'merge-base', '--is-ancestor',
                self.node_branch(run_id, ancestor),
                self.node_branch(run_id, node_id),
            ])
        except click.ClickException:
            return False
        return True

    def node_branch_exists(self, run_id: str, node_id: str) -> bool:
        """
        Whether a node's branch is already on the run's hub.

        Lets a resume tell "this node never started" from "this node
        started and left work behind", so a re-run can be seeded from
        that work rather than discarding it.

        :param run_id: Pipeline run id.
        :param node_id: The node to look for.
        :returns: Whether ``pl/<run>/<node>`` exists on the hub.
        """
        repo = self._files.run_repo(run_id)
        if not os.path.isdir(repo):
            return False
        branch = self.node_branch(run_id, node_id)
        try:
            out = self._run(
                ['git', '-C', repo, 'branch', '--list', branch]
            )
        except click.ClickException:
            return False
        return bool(out.strip())

    def node_diff_files(
        self, run_id: str, node_id: str, *, against: str
    ) -> list[str]:
        """
        Repo-relative paths a node's branch changed vs another ref.

        Lets the orchestrator judge whether a writer ACTUALLY did the
        work, by inspection alone — no agent-authored code is executed,
        so this stays safely in the trusted plane.

        *against* is resolved on the hub, falling back to
        ``origin/<against>`` so a plain base-branch name works whether
        or not the hub carries it locally.

        :param run_id: Pipeline run id.
        :param node_id: The node whose branch to inspect.
        :param against: Ref the branch was cut from.
        :returns: Changed paths (``[]`` when the trees are identical).
        :raises click.ClickException: If neither ref resolves.
        """
        repo = self._files.run_repo(run_id)
        branch = self.node_branch(run_id, node_id)
        try:
            out = self._run(
                ['git', '-C', repo, 'diff', '--name-only', against, branch]
            )
        except click.ClickException:
            out = self._run(
                [
                    'git', '-C', repo, 'diff', '--name-only',
                    f'origin/{against}', branch,
                ]
            )
        return [line.strip() for line in out.splitlines() if line.strip()]

    def node_added_lines(
        self, run_id: str, node_id: str, *, against: str
    ) -> list[str]:
        """
        Lines a node's branch ADDED versus another ref.

        Content, where :meth:`node_diff_files` gives only names — so a
        gate can ask what the writer actually wrote, not merely where.
        Added lines only: what the base tree already contained is
        somebody else's decision and not this writer's to answer for.

        :param run_id: Pipeline run id.
        :param node_id: The node whose branch to inspect.
        :param against: Ref the branch was cut from.
        :returns: The added lines, without their ``+`` marker.
        :raises click.ClickException: If neither ref resolves.
        """
        repo = self._files.run_repo(run_id)
        branch = self.node_branch(run_id, node_id)
        argv = ['git', '-C', repo, 'diff', '--unified=0']
        try:
            out = self._run([*argv, against, branch])
        except click.ClickException:
            out = self._run([*argv, f'origin/{against}', branch])
        return [
            line[1:]
            for line in out.splitlines()
            if line.startswith('+') and not line.startswith('+++')
        ]

    def alias_node_branch(
        self, run_id: str, alias_id: str, target_id: str
    ) -> str:
        """
        Point hub branch ``pl/<run>/<alias_id>`` at ``.../<target_id>``.

        A judge records a winner but publishes no branch of its own, so
        a downstream stage cannot seed ``from`` it. Creating the judge
        node's own branch as an alias of the selected winner on the hub
        makes the judge behave like any writer for inheritance: a later
        writer can cut its worktree from ``pl/<run>/<alias_id>`` and a
        review can mount it. Force-updates so it is idempotent.

        :param run_id: Pipeline run id.
        :param alias_id: Node id whose branch becomes the alias (the
            judge).
        :param target_id: Node id whose committed branch the alias
            points at (the selected winner).
        :returns: The alias branch name.
        :raises click.ClickException: On a missing run or git error.
        """
        repo = self._files.run_repo(run_id)
        if not os.path.isdir(repo):
            raise click.ClickException(
                f'no run {run_id!r}; call create_run first'
            )
        alias = self.node_branch(run_id, alias_id)
        target = self.node_branch(run_id, target_id)
        self._run(['git', '-C', repo, 'branch', '-f', alias, target])
        return alias

    def retain_node_bundle(
        self, run_id: str, node_id: str, *, against: str
    ) -> str | None:
        """
        Preserve a node's branch as a git bundle that outlives the run.

        For the implementation that LOSES. Two writers build the same
        frozen contract on isolated branches and only the winner
        publishes, so without this the loser — complete, reviewed, and
        test-passing — is deleted with the run hub. That is the most
        valuable comparison data the pipeline produces and the run dir
        holds the only copy.

        A DELTA bundle against *against*, not a full-history one: it is
        roughly twenty times smaller and restores just as well, because
        the base commit it requires is by definition already in the repo
        anyone would compare it against. Restore with::

            git fetch <bundle> refs/heads/<branch>:refs/heads/<name>

        *against* is resolved on the hub, falling back to
        ``origin/<against>``, mirroring :meth:`node_diff_files`.

        :param run_id: Pipeline run id.
        :param node_id: The node whose branch to retain.
        :param against: Ref the branch was cut from, e.g. ``"main"``.
        :returns: The bundle path, or ``None`` when the branch holds
            nothing the base does not (git refuses an empty bundle, and
            a writer that committed nothing is not worth a file).
        :raises click.ClickException: If git fails for any other reason.
        """
        repo = self._files.run_repo(run_id)
        branch = self.node_branch(run_id, node_id)
        path = self._files.retained_bundle_path(run_id, node_id)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        failure: click.ClickException | None = None
        for base in (against, f'origin/{against}'):
            try:
                # The range alone names the ref: a bundle built from
                # `base..branch` still records refs/heads/<branch>, so
                # the restoring side gets a usable branch name for free.
                self._run(
                    ['git', '-C', repo, 'bundle', 'create', path,
                     f'{base}..{branch}']
                )
                return path
            except click.ClickException as exc:
                # An empty range is not a failure worth raising: the
                # writer simply produced nothing beyond the base.
                if 'empty bundle' in str(exc).lower():
                    return None
                failure = exc
        raise failure if failure is not None else click.ClickException(
            f'could not bundle {branch!r} against {against!r}'
        )
