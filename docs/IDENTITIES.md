# One user or a user per project

There are two ways to run the launcher on a host. Pick one. Everything
else in these docs works under either, and the second is optional.

1. **One user (the default).** The server, every pipeline runner and
   every interactive agent run as the operator's users. It needs no
   setup beyond the README's requirements.
2. **A user per project.** Each project's interactive agents, and its
   pipeline runner, get an OS user and an Omnigent account of their
   own, with explicit grants and nothing inherited from the operator.

## One user

The README's setup. The server runs as one OS user, and so does every
pipeline's runner, signed in as one Omnigent account. Interactive
agents run on the operator's own `omnigent host`, as the operator's
OS user.

It is simple, and the risks are plain:

- **Every agent acts with the operator's full access.** An agent on
  the operator's host reads and writes whatever the operator can:
  their home, every checkout, every credential in it, every login.
- **Every runner can reach every project.** Runners share a user with
  each other and with the server, so one project's runner can read or
  change another's runs, mirrors and records, and the server's
  database and secrets.
- **One publish token serves every pipeline.**

On a host only you use, for projects you trust equally, that may be
fine.

## A user per project

For each project `<project>`:

| What | Who it is | Made by |
| --- | --- | --- |
| Interactive agents | OS user `agent-<project>`, its own Omnigent account | `deploy/host/setup-agent-account.sh` |
| Group `dev-<project>` | `agent-<project>` and the human, who share the checkout | the same |
| Pipeline runner | `run-<project>`: its OS user, its Omnigent account and its publish token's name | `deploy/host/setup-runner.sh` |
| Publish token | one per repo, readable by `run-<project>` only | you |

Run the scripts as root. Each refuses what is unsafe before changing
anything, and each is safe to run again.

### The project's agents

1. **Make the account.** With no agent working in the checkout:

   ```bash
   deploy/host/setup-agent-account.sh example /path/to/example alice run-example
   ```

   It makes `agent-example`: a system account with a locked password
   and no sudo, home `/var/lib/agent-example` (0700). It makes the
   group `dev-example` of the agent and the human, and hands them the
   checkout: owned by `agent-example:dev-example`, set-group-ID
   folders, nothing for others. A default ACL keeps new files
   group-writable whatever the creator's umask. The last argument is
   optional: the user who reads the checkout to clone it into the
   project's mirror, `run-example` with a runner of its own (below), or
   the server's user when every runner runs as it. It also makes
   `/var/lib/agent-handoff/example` (2750), where the agent writes
   commit messages and PR bodies and the human reads them.

   It refuses a checkout written through a link, root as the human or
   the reader, and an existing `agent-example` with another home. It
   also refuses while a systemd unit names the checkout, or while a
   process of anyone it would shut out works in it (see below).
2. **Start its host.** Install `deploy/host/omnigent-agent-host@.service`
   with your venv in place of `/path/to/venv` (its header shows how),
   then `systemctl enable --now omnigent-agent-host@example`. The unit
   runs `omnigent host` as the agent, with `NoNewPrivileges`,
   `ProtectSystem=full`, `ProtectHome`, `PrivateTmp` and the kernel
   protections. Not `RestrictNamespaces`, because Claude Code's sandbox
   needs user namespaces.

   The host stops for good after a failure a restart would not fix: a
   login it cannot use, or a server that refused it for about five
   minutes. It exits 0 then, so systemd leaves it stopped. The unit is
   also wanted by the server's unit, `omnigent-server.service`, so
   every start of the server starts any host that stopped, and a host
   that gave up while the server was down comes back with it. After
   installing a new copy of the unit, run `systemctl daemon-reload`
   and `systemctl reenable omnigent-agent-host@example` to make that
   link.
3. **Give it an Omnigent account.** As an admin, invite a member in the
   web UI (admin left off), register the account, and sign it in as
   the agent:

   ```bash
   runuser -u agent-example -- env HOME=/var/lib/agent-example /path/to/venv/bin/omnigent login http://127.0.0.1:6767
   ```

   The login lasts 30 days at most, so it needs renewing. Only a host's
   owner can create sessions on it, so create sessions as the agent's
   account and share each with the human, with edit access: the human
   can then chat in it and answer its approval cards.
4. **Put policy hooks in Claude Code's managed settings,**
   `/etc/claude-code/managed-settings.json`, owned by root. Never in
   the agent's own `settings.json`, which the agent could edit.
   `deploy/host/managed-settings.json` is an example: it runs the
   git-write hook on every Bash command. The hook refuses a command
   that changes git state, and allows reads, a plain `git fetch` and
   `git pull --ff-only`. Those two are safe only with the read-only
   token of step 5. It guards against accidents and is not a sandbox:
   git run from inside another program is not seen. Install it, and
   again after each update, with the files owned by root:

   ```bash
   cd /path/to/sbx-omnigent-launcher
   install -d -m 0755 /etc/claude-code/hooks/sbx_omnigent/git_guard
   install -m 0755 deploy/host/block_git_writes.py /etc/claude-code/hooks/
   install -m 0644 sbx_omnigent/__init__.py /etc/claude-code/hooks/sbx_omnigent/
   install -m 0644 sbx_omnigent/git_guard/*.py /etc/claude-code/hooks/sbx_omnigent/git_guard/
   install -m 0644 deploy/host/managed-settings.json /etc/claude-code/
   ```

   The settings run it as `/usr/bin/python3 -I`, isolated, so nothing
   the agent can write, such as its own site-packages or `PYTHON*`
   variables, loads into the hook. Prove it refuses before relying on
   it:

   ```bash
   echo '{"tool_input": {"command": "git push"}}' | /usr/bin/python3 -I /etc/claude-code/hooks/block_git_writes.py
   ```

   It prints a `deny` decision; with `git status` it prints nothing.
5. **Give it a GitHub token: fine-grained, read-only, expiring.**
   - Its resource owner is the repo's owner. For a repo an
     organisation owns, that must be the organisation: a token the user
     owns cannot see the organisation's private repos, and GitHub
     reports that as "Could not resolve to a Repository".
   - The agent reads other repos as clones from GitHub in its own home,
     never another account's checkout on disk. Running git in a repo
     someone else owns needs `safe.directory`, and that lets the
     owner's repo config run as the reader: `core.fsmonitor`, for one,
     runs even on `git status`.

**The git workflow.** Git writes in an agent's checkout run as the
agent, `sudo -u agent-example git -C /path/to/example ...`. The human
then pushes from a clone of their own, after
`git fetch /path/to/example <branch>:<branch>`, which works without
`safe.directory`. The human's own `safe.directory` must not list agent
checkouts. Check with
`git config --show-origin --get-all safe.directory`: the `--global`
form skips included files.

### The project's runner

See [A runner per project](CLOUD.md#a-runner-per-project): the sbx
service, `deploy/host/setup-runner.sh`, the runner's account
`run-example`, its environment file and its publish token. Name
`run-example` as the reader when you set up the project's agents, so
the runner can clone the checkout.

A project that named the server's user as its reader, and later gets a
runner of its own, is set up again with `run-example` as the reader.
Then take the server's user off:

```bash
sudo /path/to/sbx-omnigent-launcher/deploy/host/drop-checkout-reader.sh /path/to/example <server-user>
```

Both scripts first run `deploy/host/check-path-unused.sh`. They change
nothing while a systemd unit names the checkout, or while a process
that would lose access works in it. A running process keeps its
working folder after it loses access, so the failure would show only
at its next start, perhaps days later. So no service runs from a
checkout: give the server a working folder of its own, such as its
home. After dropping a reader, restart each service it runs and check
that it comes back. Run the check yourself before any other change
that takes access away:

```bash
sudo /path/to/sbx-omnigent-launcher/deploy/host/check-path-unused.sh --only <user> /path/to/example
```

### Runs the project's agents start

Optional: see [Runs an agent starts](CLOUD.md#runs-an-agent-starts).
`deploy/host/setup-campaign.sh` installs a unit that runs one fresh
run as `run-example`, from GitHub and approved by your review there,
and a polkit rule that lets `agent-example` start it and nothing else.
A runner that reads its pipeline from GitHub needs no read access to
the checkout.

### Checks that prove each boundary

As the agent (`runuser -u agent-example -- <command>`):

- It cannot read the human's home, another project's checkout, or
  another agent's home.
- It can write its own checkout, and a file it makes there is
  group-writable.
- It cannot use sudo, and cannot write `/etc/claude-code`.
- A push with its token is refused: the token is read-only.

As the human:

- `git status` in the agent's checkout is refused for dubious
  ownership, and `git fetch /path/to/example <branch>:<branch>` from
  your own clone works.

For the runner, see the checks in
[A runner per project](CLOUD.md#a-runner-per-project).
