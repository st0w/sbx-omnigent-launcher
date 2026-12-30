"""
Host-side git for one pipeline run: branch-as-artifact.

A pipeline RUN keeps ONE shared "hub" clone of the canonical mirror
(``<run>/repo``) that aggregates every node's branch. Each node gets
its OWN standalone clone of that hub under ``<run>/nodes/<node>`` — a
full ``.git`` DIRECTORY, not a linked ``git worktree`` — so git works
normally inside the node's microVM mount (a linked worktree's ``.git``
file points at the hub's path, which is NOT mounted into the VM,
leaving git broken and confusing agents that orient via ``git
status``/``git diff``). A node's branch is seeded from an upstream
node's branch (inheritance) or the base, then pushed back to the hub
so a downstream writer can inherit it, a judge can compare competing
candidates, and publish/merge can find it. All git stays in the
trusted plane; agent VMs only edit files in their mount.

- ``files``: where a run's folder, hub, clones and records are, and
  the run's state and artifacts written there.
- ``hub``: the hub clone and what its branches hold.
- ``clone_state``: a node clone's state against the hub.
- ``tracked_files``: committable files written into a node clone.
- ``node_clones``: a writer's clone, from cut to commit.
- ``reader_trees``: the read-only trees reviewers and judges mount.
- ``disposal``: removing clones and runs under the worktree root.
- ``publish``: pushing a node's branch and opening its pull request.

:class:`~sbx_omnigent.worktrees.WorktreeManager` composes them.
"""
