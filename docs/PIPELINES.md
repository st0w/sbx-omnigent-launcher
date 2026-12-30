# Declarative pipelines

A **pipeline** lets you describe a whole swarm — who's on it, what each agent
runs, and how their work flows — in a single `pipeline.yaml`, then fire it with
one command. No coordinator chat, no agent ids to copy, no long CLI kickoff.
It's the Polly-style "define it in YAML, run it" experience for sbx swarms.

```
omni-sbx server -c config.yaml                            # once; serves every pipeline
python -m sbx_omnigent.runner -c pipeline.yaml \          # fires the run
  --canonical-root /srv/swarm/canonical \
  --worktree-root  /srv/swarm/worktrees
```

> The runner is also exposed as the `omni-sbx-pipeline` console script
> (`omni-sbx-pipeline -c pipeline.yaml …`). If it isn't on your PATH yet — an
> older editable install can predate the entry point — either reinstall
> (`uv pip install -e .`) or use the `python -m sbx_omnigent.runner` form above,
> which always works. Both take the same flags.

Worked examples: [`../examples/quickstart/`](../examples/quickstart/) (the
minimal all-Claude pipeline — start here),
[`../examples/mixed-models/`](../examples/mixed-models/) (a heterogeneous review
swarm), and [`../examples/tdd-race/`](../examples/tdd-race/) (a TDD writer feeding
two competing coders, judged and merged).

## Why two commands

- **`omni-sbx server`**: the Omnigent server with the sbx provider. One server
  serves every pipeline, side by side; it needs no pipeline file.
- **The runner** (`python -m sbx_omnigent.runner` / `omni-sbx-pipeline`):
  installs the pipeline's agents, builds its image when missing, provisions the
  worktrees and microVMs, drives the DAG to completion, and publishes.

**The runner installs the agents at the start of every run,** through
Omnigent's `POST /v1/agents`, as the account it signed in as. Each is installed
under `pipeline-<pipeline>-<agent>`, from the file as it is then: its prompt
with the pipeline `context` added, its harness and its skills. Reinstalling
replaces an agent's bundle, and a session already running keeps the one it
started with. The `pipeline-` prefix is not `pl-`: a server started with the
retired `--pipeline` flag registered `pl-<pipeline>-<agent>` agents, Omnigent
keeps them, and it refuses to install an agent under a server agent's name. The
server's agent store must keep user agents, or the first install is refused,
saying so.

**The runner records the run's image in the run's folder** (`image.json`,
beside `state.json`, out of every VM's reach), and each of the run's agent VMs
boots it. So every setting reaches the next run or resume, with no server
restart, `image:` included.

**`--pipeline` is retired.** The server ignores it, with a warning, so a server
command that still passes it keeps working; remove it from the command.

## Anatomy of a pipeline.yaml

```yaml
version: 1                 # optional; the file format, and 1 is the only one
name: my-pipeline          # optional; defaults to the file stem. Namespace root.
repo: /path/to/project     # or a GitHub URL — worktrees are cut from here
base_branch: main          # optional; default branch to cut from / publish onto
publish: pr                # pr | local | none  (or a mapping; see below)
                           #   { mode: pr, branch: pick }
plan_artifact: docs/plans/my-pipeline.md   # optional; where the approved plan is
                                           # committed (default docs/plans/<name>.md)

task: |                    # optional — see "Task-optional" below
  What to build.
acceptance: |              # optional — the done contract, relayed to every agent
  How it's judged complete.
context: |                 # optional — project-wide guidance baked into every
  Facts every agent shares.  #   agent's system prompt (see "Shared agent context")
setup: |                   # optional — how an agent prepares its VM before
  curl -sSf https://sh.rustup.rs | sh -s -- -y   #   working (see "Verification")
generated: ["*.lock"]      # optional — files that don't count as implementation
guarded: ["deny.toml"]     # optional — files that ARE a check (see Guarded checks)
disk:                      # optional — per-unit estimates for the startup disk
  per_worktree_gb: 0.2     #   preflight; the defaults suit a COMPILED project
prewarm: false             # optional — default true; see "Pre-warm"
egress: [sh.rustup.rs, static.rust-lang.org]  # optional — hosts setup and the
                           #   gate fetch, checked before any turn (see
                           #   "Declared egress")
image:                     # optional — the toolchain, built ONCE into a local
  from: ghcr.io/omnigent-ai/omnigent-host:v0.20.0  #   template that every agent
  setup: |                 #   VM and the gate boot (see "A prebuilt toolchain
    apt-get update && apt-get install -y jq  #   image"). SHELL, run as root.
verify:                    # optional — the mechanical gate run before publish
  coverage_min: 95         #   substituted for {coverage_min} in the command
  setup: |                 #   SHELL (not prose) — prepares the gate's own VM
    curl -sSf https://sh.rustup.rs | sh -s -- -y
    . "$HOME/.cargo/env"
  command: |               #   exit 0 publishes; anything else does not
    cargo test --workspace
    cargo llvm-cov --workspace --fail-under-lines {coverage_min}
  demo: ./scripts/demo.sh  #   optional — its output becomes the PR's proof
  image: ghcr.io/omnigent-ai/omnigent-host:v0.20.0  # optional — pin the gate's VM
                           #   to the image your agents use (default: `:latest`;
                           #   not allowed with `image:`, which the gate boots)
  user: gate               # optional — the ordinary user every gate step runs as
                           #   (default: the image's, root). See "The gate user"
# task/acceptance/context each accept a *_file variant (task_file:, acceptance_file:,
# context_file:) that reads the text from a path relative to this yaml — pick ONE
# of the pair. See "Text from a file" below.

agents:                    # WHO is on the pipeline
  <name>:
    template: coder        # a shipped role prompt (see Templates), OR:
    prompt: |              #   an inline prompt, OR
      ...
    prompt_file: ./p.md    #   a prompt read from a file (relative to this yaml)
    harness: claude-native # default: claude-native
    model: claude-sonnet-5 # optional; pinned at session create
    effort: medium         # optional; Claude and codex (agy: set it in the model id)
    skills: ./skills/tdd   # optional; a dir copied into the agent's bundle

stages:                    # the DAG — what runs, in what order, with what edges
  - { id: plan,  run: plan }
  - { id: build, run: build, write: true, needs: [plan] }
  - id: review
    run: [sec, bugs]
    needs: [build]
    gate: consensus
    on_block: build
```

### What the file is checked against

The file is checked before anything starts. Every key and value that is wrong
is named at once, one per line; the checks across stages (references, which
kind a stage is) follow and name the first problem they find.

- **Unknown keys are refused, everywhere.** A misspelt key (`on_blok:`) used to
  be ignored, so the stage ran without it and nothing said so. The refusal names
  the block, the key, and the keys that block takes.
- **Only the documented spelling of a key is read**, e.g. `from:` on a stage
  and `timeout:` in `verify:` and `image:`.
- **A key set to null is the same as leaving it out.**
- **`true`/`false` keys take only `true` or `false`.** `write: 1` is refused.
- **A `parallel:` stage sets only its `id` and `parallel:`.** Anything else
  goes on its sub-stages.

YAML anchors and merge keys (`<<: *defaults`) still work, but the anchor has to
sit on a real key, such as the first agent that uses it: a top-level key kept
only to hold an anchor is an unknown key.

### A shared base: `extends:`

Several projects can share one base file: the agents, their models and efforts,
the stages and the image. Each project keeps a small file that names the base
and adds what is its own:

```yaml
# /path/to/project/pipeline.yaml
extends: ../pipeline-config/base.yaml   # relative to this file
repo: /path/to/project
task_file: brief.md
image:
  setup: |                              # this project's toolchain
    apt-get install -y build-essential
publish: pr                             # the base names the branch
```

- **The base is read first, and the project file is merged onto it.** A
  mapping (`image:`, `publish:`) merges key by key. Any other value (a list
  such as `stages:`, a string, a number) replaces the base's. A key set to null
  leaves the base's value as it is.
- **`extends:` names the base relative to the file that writes it,** or by
  its absolute path.
- **A relative path resolves against the file that wrote it.** A base agent's
  `prompt_file` or `skills` is read from the base's folder; the project's
  `task_file` from the project's.
- **A base may extend another base,** and files that extend each other in a
  circle are refused.
- **Every check runs on the merged document,** never on one file alone, and a
  refusal names the files it merged. The pipeline's name defaults to the
  project file's name.

**What each file may hold.** The base lives in a config repo the projects share,
and the project file in the project's own repo. Each file holds only its own
tier's settings, checked before the merge, and a refusal names the file and
every setting it may not hold:

| Tier | Settings |
|---|---|
| Base | `agents`, `stages`, `prewarm`, `turn_timeout`; `image.from`, `image.claude_plugins`, `image.cpus`, `image.memory`, `image.timeout`; `publish.branch` |
| Project | `name`, `repo`, `base_branch`; `task`, `acceptance`, `subtasks`, `context`, `setup` and their `*_file` forms; `plan_artifact`, `generated`, `guarded`, `test_paths`, `egress`; `verify` (the whole block); `disk`; `image.setup`; `publish.mode` |
| Both | `version`, `extends` |
| Host only | none: logins, tokens, keys, the server URL and the VM budget are never pipeline settings |

- **The lists are fixed.** A setting no list names is refused in both tiers, so
  a new setting can be shared or overridden only once it is placed on purpose.
- **A project publishes only when its file says so.** The base may name which
  stage's branch is published, but not whether anything is: with no
  `publish:` in the project file, nothing is published. `publish: pr` (or
  `local`) in the project file keeps the base's branch.
- **A file that extends nothing** is a whole pipeline on its own and may hold
  every setting, as before.

**The launcher ships one base,** `pipelines/full-cadre.yaml`: every role, from
planning through the security scan. It is a live configuration, not an example:
a project file that extends it from the deployed launcher runs whatever it says
on its next start. A project file names it by its full path, such as
`/path/to/sbx-omnigent-launcher/pipelines/full-cadre.yaml`.

**Checking a file: `omni-sbx-validate`.** It runs the loader's own checks, so it
refuses exactly what a run would:

```sh
omni-sbx-validate pipeline.yaml                       # as the runner loads it
omni-sbx-validate --tier base base.yaml               # a base alone
omni-sbx-validate --tier project pipeline.yaml        # a project file alone
```

- **`--tier pipeline`** (the default) loads each file with every base it
  extends.
- **`--tier base`** checks a base, and the bases it extends, without a project.
- **`--tier project`** checks a project file without reading its base, so the
  project's repo can check it where the base repo is not checked out.
- **Alone, a file is held to its tier and merged with a stand-in** for what the
  other tier supplies (a repo for a base, a writer agent for a project file, the
  other half of `image:`), then put through every check. What spans both files,
  such as a base's `image:` that the project file gives no `setup`, is checked
  when the project file is loaded whole.
- **Exit status:** 0 when every file passes, 1 when any is refused, 2 on a
  usage error. Each file gets a line: `ok` on standard output, or `refused` and
  the reason on standard error.
- **Omnigent is needed only by agents.** Two checks use Omnigent's own rules:
  that an agent's harness can run the model it pins, and that a Codex agent's
  effort is one Codex is launched with. Omnigent is loaded only for those. A
  project file holds no agents, so `--tier project` runs anywhere. A file whose
  agents need those rules, checked where Omnigent is not installed, is refused
  with a message saying so, never passed with the check skipped.

**In a project repo: pre-commit and CI.** Omnigent is not published, so a
project repo checks its file with `--tier project`, through uv. Add a local hook
to the project's `.pre-commit-config.yaml`, pinned to a launcher commit by its
full SHA, which unlike a tag cannot be moved:

```yaml
repos:
  - repo: local
    hooks:
      - id: omni-sbx-validate
        name: pipeline file holds only project settings
        # The launcher commit whose checks to run, by full SHA.
        entry: uvx --from git+https://github.com/st0w/sbx-omnigent-launcher@<commit-sha> omni-sbx-validate --tier project
        language: unsupported
        files: ^path/to/pipeline\.yaml$
```

- **`files:` names the project's pipeline file.** Every file the hook is given
  must extend a base; a file that extends nothing is refused under
  `--tier project`.
- **uv must be installed** wherever the hook runs. `uvx` installs the launcher
  at that commit into its own environment, with its dependencies resolved
  within the ranges the launcher declares, and caches it.
- **Moving the pin:** a new launcher check reaches the project when the SHA in
  `entry:` is moved to a newer commit.

In the project's CI, run the same hook, so the check cannot be skipped by
committing with `--no-verify`. Pin each action to a full commit SHA, as the
launcher's own `.github/workflows/ci.yml` does:

```yaml
jobs:
  pipeline-file:
    runs-on: ubuntu-latest
    permissions:
      contents: read
    steps:
      - uses: actions/checkout@<sha>  # v7.0.1
      - uses: astral-sh/setup-uv@<sha>  # v10.4.0
      - run: uvx pre-commit@4.7.0 run omni-sbx-validate --all-files
```

The launcher's CI runs the same check on `examples/shared-base/pipeline.yaml`,
on a runner without Omnigent, so a launcher change that would make checking a
project file need Omnigent fails there first.

### `agents:`

Each entry names one participant. The **prompt** comes from a shipped
`template`, an inline `prompt`, or a `prompt_file` (exactly one). `skills:`
points at a directory that's copied into the agent's bundle verbatim,
Polly-style, to augment the base prompt with repo- or role-specific guidance.

The **harness** defaults to `claude-native`; set `antigravity-native` for an agy
agent or `codex-native` for Codex. Model and effort are **not** baked into the
bundle — native harnesses ignore a spec-declared model. The runner applies them
per session at create time (`model_override` / `reasoning_effort`), which reaches
every harness: `--model` at launch for the native CLIs, spawn env for the SDK.
Effort is honored by the Claude and codex harnesses. **For agy, effort is the tier
in the model id** (`gemini-3.8-flash-low`, `-medium`, `-high`; `agy models` lists
them), so an agy agent with `effort:` is refused when the pipeline loads, and by
`omni-sbx-swarm start`. agy's own `--effort` flag sets the same thing, and agy
refuses the two when they disagree. Codex takes effort
as a `-c` config value, so the launcher only passes one from a fixed ladder
(`none` through `xhigh`). A `codex-native` agent pinned to anything else, such as
`max`, is refused when the pipeline loads instead of running at codex's default.

**A Claude agent runs the model it pins, including one outside the families.**
Omnigent launches a Claude session's pinned model only if Claude Code's `/model`
picker lists it. The picker lists the default and the four family aliases
(`sonnet`, `fable`, `opus`, `haiku`), each resolving to a single id, so any
other model is dropped before launch: the default runs and the pin is cleared,
with only a warning inside the VM. Live, a reviewer pinned to `claude-mythos-5-2`
ran on `claude-sonnet-5-5`, although the same login served Mythos when asked for
it by id. A pin to an older version of a family goes the same way once its alias
moves on (`claude-fable-5-1` after `fable` resolved to 5.2).

So the launcher puts each Claude agent's pinned model in its VM's one extra
picker slot (`ANTHROPIC_CUSTOM_MODEL_OPTION` in `~/.claude/settings.json`)
before the host starts. The runner passes the model in the session's mount
sentinel (`#ro/claude-mythos-5-2`), which Omnigent lowercases and holds to git's
branch-name rules. So a Claude agent's model must be lowercase letters and
digits joined by single `.` or `-`, like `claude-mythos-5-2`. Anything else,
such as `claude-opus-4-8[1m]`, is refused when the pipeline loads. The model
must still be one the Claude login can use: the slot makes the picker offer it,
not the account serve it.

### `stages:` — the DAG

Each stage is one node (or a `parallel:` fan-out of nodes). A node's **kind** is
inferred from its keys:

| Kind | Trigger | Mount | Does |
| --- | --- | --- | --- |
| **reader** | (default) | `:ro` | Produces text (e.g. a planner's design) consumed downstream as context. |
| **writer** | `write: true` | isolated `rw` worktree + branch | Implements; its committed branch is the artifact. |
| **review** | `gate:` / `on_block:` | `:ro` on the target writer's branch | One or more reviewers vote via a `VERDICT:` line; a block loops findings back to `on_block`. |
| **judge** | `selects:` | `:ro` compare tree | Reads competing writer branches side by side and picks a winner via a `SELECT:` line. |
| **check** | `checks: <tests stage>` or `checks: <plan stage>` | `:ro` on the tests branch, or the base tree | Checks the frozen suite before the writers start, or the plan's claims before the plan is final; a `DISPUTED:` line stops the run or reopens approval. See [A contract check before the writers](#a-contract-check-before-the-writers) and [A plan check inside approval](#a-plan-check-inside-approval). |
| **scan** | `scans: <writer>` | a fresh `rw` clone of the writer's branch | Runs the `claude-security` plugin over the module's changes; a Critical or High finding goes back to `on_block`, then the review in its `needs` and the scan run again. See [A security scan before publishing](#a-security-scan-before-publishing). |

Stage keys:

- **`id`** — unique; also the branch/dir label.
- **`run`** — one agent name (solo node) or a list (a review group sharing a gate).
- **`write: true`** — mark a writer (isolated `rw` worktree on its own branch).
- **`needs: [id, ...]`** — DAG edges. For a writer, the first upstream *writer*
  branch in `needs` seeds this node's worktree (inheritance). For a review, the
  first writer in `needs` is the tree under review. For a judge, the writer nodes
  in `needs` are the candidates.
- **`from: <id>`** — override the seed branch explicitly (which upstream branch a
  writer's worktree is cut from).
- **`gate: consensus`** + **`on_block: <writer-id>`** — a review stage: all
  reviewers must `VERDICT: APPROVED`; any block relays the findings to the writer
  and re-runs, up to a round cap.
- **`selects: branch`** — a judge: picks a winning candidate branch. The judge
  publishes its winner as its **own** branch (`pl/<run>/<judge-id>`), so a later
  stage can build on the outcome — a writer can seed `from: <judge-id>` (e.g. a
  `refactoring` pass on the winner) and a review can gate it before publish.
- **`scans: <writer-id>`** (+ optional **`scan_effort: low|medium|high`**) — a
  security scan of that writer's branch with the `claude-security` plugin. See
  [A security scan before publishing](#a-security-scan-before-publishing).
- **`parallel: [ <stage>, ... ]`** — concurrent isolated sub-nodes (competing
  writers). A parallel stage sets nothing but its `id` and `parallel:`. Every
  sub-node starts at once; the host's VM budget alone decides how many VMs
  run, and a node whose VM does not fit waits for room (see the host-wide VM
  budget in `docs/CLOUD.md`).

**Omit `stages:` entirely** and the runner synthesizes the classic swarm:
`build` (the first coder/tdd-writer agent, or one named `build`/`coder`) →
`review` (every other agent, consensus, loop-back). So a minimal pipeline is just
`agents:` + `repo:`.

### `publish:`

- `local` — push the winning/last branch to `repo` under `pipeline/<run>`; you
  merge it when ready.
- `pr` — push + open a **draft** GitHub PR (needs `gh` authed; `repo` a GitHub URL).
- `none` — leave the branch, publish nothing.

Or a mapping to publish a specific node's branch: `publish: { mode: pr, branch: pick }`.

**Pull request titles.** A campaign module's request is titled
`[pipeline] <name> — <id>: <module title>`. A single pass's is
`[pipeline] <name>: <title>`, where the title is the heading the plan of record
opens with: a `# <title>` line that is the plan's first line, which the stock
`planner` template asks for. With no such line, or no planner, it is the first
line of `task:`, and with neither it is `[pipeline] <name>`. A planner template
of your own should open its plan the same way.

**Reviewing a campaign's pull requests.** Every module's request targets
`base_branch`, so you never choose what to merge into, and merging one with its
branch deleted never affects another.

A module is built on the one before it, records included: its plan, decisions,
reviews and security folder under `docs/plans/`, which is how the next module's
planner reads them. So while the earlier request is still open, a later one also
shows the earlier module's changes and records. From the second
module on, the description starts with a note that names the earlier request and
links **that module's changes only**: GitHub's view of this request's own commits,
which you can review and comment on as usual. The link is built from commit ids,
so deleting branches never breaks it. The note is left out when `base_branch` on
GitHub already contains everything the module was built on (the earlier request
merged before this module started): the request then shows only its own changes.

The request opens with a link to GitHub's comparison view, because its number
isn't known until it exists, and the runner then edits the description to the
in-request view. That edit uses GitHub's REST API, so a classic publish token
needs only the `repo` scope (`gh pr edit` would also need `read:org`).

Once the earlier request has merged, the later one shows only its own changes. A
merge commit does that by itself. After a squash or rebase merge, press **Update
branch** on the later request (or run `gh pr update-branch <number>`) first.

Modules used to be *stacked*: each request's base was the previous module's
branch. Merging that request with its branch deleted closed the next one, which
cannot be reopened while its base is gone, so `publish.stack: true` is now
refused at load. `stack: false` is accepted and changes nothing.

`pr` mode needs a **GitHub** target. That is the pipeline's `repo:` by default, so
a local-path `repo:` plus `mode: pr` cannot open a PR — the runner refuses this at
**startup**, before provisioning anything, rather than failing after the build.
Keep `repo:` local for a fast clone and publish to GitHub with `--publish-repo`.

### Publishing identity

By default the `git push` and `gh pr create` run on whatever git/`gh` credentials
the host already has — i.e. the human who started the run. To publish as a
**dedicated pipeline account** instead, hand the runner that account's token
without putting it on the command line:

```bash
python -m sbx_omnigent.runner -c my-pipeline.yaml \
  --canonical-root /srv/swarm/canonical --worktree-root /srv/swarm/worktrees \
  --publish-repo https://github.com/org/proj \
  --publish-token-command 'secret-tool lookup service pipeline-pat'
```

- **`--publish-token-command`** — run as **argv** (never through a shell); its
  stdout is the token.
- **`--publish-token-file`** — read the token from a mode-`0600` file instead.

The secret never reaches your shell history or `ps`; it is injected into **only**
the `git push` and `gh pr create` children — not the runner's own environment, so
no other subprocess inherits it — and it is scrubbed from any failure message,
since git and gh can echo a credential back in their errors. A bad path or a
failing retrieval fails in seconds, before provisioning.

git never reads `GH_TOKEN` itself, so the push is given its own credential
helper:

- **The host's git credential helpers are cleared**, so the push never falls
  back to the host's own identity.
- **`gh auth git-credential` answers with the token, for github.com only.**
  The token is never offered to another host, and `gh` must be on the runner's
  `PATH`, as it already is for `gh pr create`.

A `repo:` on GitHub (`https://github.com/...`) is cloned and fetched the same
way, with the token and the same helper, so a run reads the code it builds on as
its own identity, never as the host's. Any other `repo:`, such as a local
checkout or an ssh remote, is fetched without the token.

Both are **CLI flags only, never `pipeline.yaml` keys**: a token command inside a
shareable pipeline file would turn merely running that file into arbitrary code
execution on the host.

Any credential store works, so this stays portable:

| Store | `--publish-token-command` |
| --- | --- |
| libsecret (GNOME Keyring) | `secret-tool lookup service pipeline-pat` |
| `pass` | `pass show ci/pipeline-pat` |
| macOS Keychain | `security find-generic-password -w -s pipeline-pat` |
| HashiCorp Vault | `vault kv get -field=token secret/ci/pipeline` |
| AWS Secrets Manager | `aws secretsmanager get-secret-value --secret-id ci/pipeline --query SecretString --output text` |

#### Publishing as a GitHub App

**A GitHub App can publish in place of a person's account.** An App needs no
paid seat on GitHub, and it is never a person, so it can never approve a plan it
proposed (see [Approval on GitHub](#approval-on-github)).

1. Create the App under the organization that owns the repositories, installable
   only on that account, with no webhook and no user authorization. Give it
   these repository permissions and no others:
   - **Contents**, **Pull requests** and **Issues**: read and write;
   - **Metadata**: read, which GitHub sets for every App.

   Leave **Workflows** off: a push that changes `.github/workflows/` is then
   refused, so a run can never change the repository's CI.

   GitHub judges a new branch against the base branch as it is at push time,
   not against the commit the run started from. So when the base changes a
   workflow while a run is under way (a Dependabot bump of an action, say),
   the run's branches carry the older copies, and GitHub reads that as the run
   changing them. Before each push, the runner fetches the base's tip and, when
   its `.github/workflows/` differs from the branch's, merges that tip into the
   branch first. That covers the plan's pull request and each module's. A merge
   rather than a copy of the files, so the pull request still shows only the
   run's own changes; and only then, so a base that moved elsewhere costs a run
   no merge. A merge that conflicts stops the push, naming the files and the
   node's clone. Until 2026-12-27 such a push was refused, and the run stopped
   with its plan settled and nowhere to go.
2. Install it on the repositories runs publish to, and only those.
3. Generate a private key, and keep it on the runner's host, readable only by
   the runner's user (mode `0600`). Whoever reads it can publish as the App.
4. Mint the token with the launcher's own command, which prints only the token:

```bash
--publish-token-command '/path/to/venv/bin/python -m sbx_omnigent.github_app_token --app-id <app id> --installation-id <installation id> --key /path/to/app-key.pem --repo org/proj'
```

The command signs a short JWT with `openssl`, so no extra library is needed, and
asks GitHub for an installation token held to the permissions above and, with
`--repo`, to those repositories. It refuses a key that is a link, not a regular
file, or readable by its group or others. An installation token lasts an hour:
the runner reads it once, and when GitHub rejects it later in a long run, runs
the command again and retries once with the new token.

The token stays in the trusted host plane. It is never mounted or injected into a
microVM — agents never run git.

#### A read-only token for an agent

**The same command mints a token that can only read**, with `--read-only`: the
repository's contents, pull requests and issues, and what CI and scanners report
on it. Use it for an agent account that reads repositories but never writes.
The agent never holds the key: it asks a socket, and systemd mints the token as
the key's owner.

1. **Give each such agent an App of its own**, installed only on the
   repositories that agent may read. GitHub then refuses every other
   repository, wherever the key goes. One App per agent is what holds each
   agent to its own repositories: every key of one App reaches everything that
   App is installed on. Give it these repository permissions at **Read-only**,
   and no others:
   - **Contents**, **Issues**, **Pull requests** and **Metadata**;
   - **Actions**, **Checks** and **Commit statuses**: CI runs, logs and results,
     whether a workflow or a CI App reports them (`gh pr checks` reads checks);
   - **Code scanning alerts** and **Dependabot alerts**.

   Leave **Secret scanning alerts** off: they hold the leaked secrets
   themselves. Every permission listed is needed: GitHub refuses the whole
   token request if the App's installation lacks one the mint asks for, so an
   App missing any of them gets no token at all.
2. **Make a user that owns the key and nothing else**, one per agent, and put
   the key where only that user can read it:
   - `/etc/gh-reader/<project>/app-key.pem`, mode 0600;
   - in a folder of mode 0700, both owned by `gh-reader-<project>`.
3. **Install the socket and its service** from `deploy/host/`, one copy of each
   per agent: `gh-reader-PROJECT.socket` and `gh-reader-PROJECT@.service`.
   - Only `agent-<project>` may connect to the socket.
   - Each connection runs the fixed mint command as `gh-reader-<project>`, and
     the token comes back on the connection.
   - The agent can pass nothing: no arguments, no environment, no input.
   - The App's IDs and the repositories go in `/etc/gh-reader/<project>.env`,
     owned by root.
   - The units' comments show how to install them.
4. **Point the agent's git and `gh` at the socket**, in the agent's account:

```sh
git config --global credential.https://github.com.helper '!/path/to/venv/bin/python -I -m sbx_omnigent.github_token_socket --socket /run/gh-reader/<project>.sock git-credential'
```

```sh
#!/bin/sh
# A gh wrapper, ahead of the real gh on the agent's PATH.
GH_TOKEN=$(/path/to/venv/bin/python -I -m sbx_omnigent.github_token_socket --socket /run/gh-reader/<project>.sock token) || exit 1
export GH_TOKEN
exec /path/to/real/gh "$@"
```

**Why a socket, not sudo:** the agents' hosts run with `NoNewPrivileges=yes`
(see `deploy/host/omnigent-agent-host@.service`), under which sudo cannot work.
The socket needs neither sudo nor setuid.

**Why `-I`:** without it, Python would import from the caller's working folder
and read its `PYTHON*` variables.

A failed mint closes the socket with nothing sent. The client then says so, and
the reason is in the journal of `gh-reader-<project>@*`. Every token is minted
fresh and kept nowhere: git's `store` and `erase` do nothing.

#### Changing what an agent may read

**An agent's reach is set in two places, and both must name the repository:**
- **The App's installation on GitHub:** what GitHub lets the App reach at all.
- **`REPOS` in `/etc/gh-reader/<project>.env`:** what each token asks for.

Neither needs a reload or a restart: each mint starts a fresh service, which
reads the env file again.

**To let an agent read one more repository:**

1. **On GitHub,** add the repository to the App's existing installation: the
   organization's Settings → GitHub Apps → the agent's App → **Configure** →
   Repository access. Don't install the App a second time.
2. **On the host,** add it to `REPOS`:

```sh
AGENT_PROJECT=proj
REPO_TO_ADD=org/other
sudo sed -i "/^REPOS=/ s#\$# --repo $REPO_TO_ADD#" "/etc/gh-reader/$AGENT_PROJECT.env"
grep REPOS "/etc/gh-reader/$AGENT_PROJECT.env"
```

3. **Check it, as the agent.** `-H` matters: without it, git reads the config of
   whoever runs `sudo`, not the agent's, and asks for a username.

```sh
cd / && sudo -H -u "agent-$AGENT_PROJECT" env GIT_TERMINAL_PROMPT=0 git ls-remote "https://github.com/$REPO_TO_ADD" HEAD >/dev/null && echo "agent-$AGENT_PROJECT can read $REPO_TO_ADD"
```

**To take a repository away, work in the reverse order:**
1. **Take it out of `REPOS` first.**
2. **Then remove it from the installation.**

GitHub refuses the whole token request if `REPOS` names a repository the
installation doesn't cover. Done the other way round, the agent would lose every
repository, not just that one.

Write the whole `REPOS` line, listing the repositories to keep. Cutting one
name out of the line could also cut part of another whose name starts the same
way.

```sh
AGENT_PROJECT=proj
REPOS_TO_KEEP='--repo org/proj --repo org/docs'
grep REPOS "/etc/gh-reader/$AGENT_PROJECT.env"
sudo sed -i "s#^REPOS=.*#REPOS=$REPOS_TO_KEEP#" "/etc/gh-reader/$AGENT_PROJECT.env"
grep REPOS "/etc/gh-reader/$AGENT_PROJECT.env"
```

### The pipeline and the code from GitHub

**With `--pipeline-in-repo <path>`, a run takes its pipeline and the code it
builds on from the repository's default branch on GitHub**, as it stands when the
run starts, in place of `-c`. A run an agent starts then does only what was
reviewed and merged: no checkout an agent can change is read, and no local copy
has to be kept current.

```bash
python -m sbx_omnigent.runner --pipeline-in-repo omnigent/pipeline.yaml \
  --publish-repo https://github.com/org/proj \
  --publish-token-command 'secret-tool lookup service pipeline-pat' ...
```

- **The repository is `--publish-repo`**, fetched with the publish token into the
  run's mirror (see above). The runner reads the default branch's commit there.
- **Only the pipeline's own folder, at that commit, is written**, to a private
  temporary folder, which is removed once the agents are installed.
- **The pipeline may read files only from that folder**, plus the bases the
  launcher ships under `pipelines/`, which it may `extends:`. A file it names
  elsewhere, through `..`, an absolute path or a link, is refused.
- **Its `repo:` must be that repository**, and its `base_branch:`, if set, that
  branch: the run builds on the code its pipeline was read with.
- **The run builds on that very commit**, even if the branch moves before the
  run's own clone is made. The console names the commit, and the run records it
  in its folder, as `pipeline-source.json`, with the repository, branch and
  path.
- **A resume reads the pipeline at that commit again**, not at the branch's
  commit now: a pipeline merged since could change what the finished stages
  meant. The commit comes from the run's own record, which proves nothing alone,
  so it must still be on the default branch: a commit only an unmerged branch
  holds is refused. The run's clone is reused as it is, so the code stays at
  that commit too.
- **A resume names its run with `--run-id`.** The run's folder sits under its
  pipeline's name, which is known only once the pipeline is read, so the run is
  found by its id among every pipeline's runs, by a record naming the same
  repository and path. No such run, or two of them, is refused, as is a pipeline
  read at the commit whose name is not the folder's.

```bash
python -m sbx_omnigent.runner --pipeline-in-repo omnigent/pipeline.yaml \
  --publish-repo https://github.com/org/proj --run-id m6 --resume ...
```

With `scripts/run-runner.sh`, set `OMNI_PIPELINE_IN_REPO` to the pipeline's
path in place of `OMNI_PIPELINE`. Setting both is refused.

## Shared agent context

A top-level **`context:`** is project-wide guidance — facts every agent should
share regardless of role (the stack, conventions, where the module under work
lives, what must not change). It is **baked into every agent's system prompt**
once, at materialize time, appended after each role prompt as a delimited
section:

```yaml
context: |
  This is a Django 5 service; the module under work is net.py.
  Use pytest, follow PEP8, never touch files under migrations/.
```

Because it lives in the stable system-prompt prefix rather than being re-sent in
each turn's user message, it is **smaller for multi-turn agents** (the
interactive planner, loop-back fixes) — one copy in the window instead of one per
turn — and cache-friendly, while being identical for single-turn nodes. It
composes with per-agent `skills:`/`prompt` (role- or agent-specific additions
layered on top).

Since it's baked into the bundle, an edit to `context:` reaches the agents when
the next run (or resume) installs them; no server restart. A session already
running keeps the context it started with. For context that varies per run, put
it in `task:`/`acceptance:` instead (those are relayed per-turn).

**Keep it small: a claude-native agent's instructions have a size limit.**
Omnigent starts Claude Code inside tmux and passes the agent's instructions (its
role prompt plus `context:`) on that command line, and tmux refuses a command
over about 16 KB. Over the limit the terminal never starts, and the run fails on
the agent's first turn. So the pipeline refuses to load a claude-native agent
whose instructions exceed 14,000 bytes, naming the agent and how many bytes come
from its role prompt and how many from `context:`. The shipped role prompts are
up to about 6 KB, which leaves roughly 7 KB for `context:`. Move longer material
into `task:`, which is sent as a turn and has no such limit. codex-native and
antigravity-native agents are not affected.

### Text from a file

Any of the three top-level text fields can be read from a file instead of pasted
inline, via a **`<key>_file:`** sibling — `task_file:`, `acceptance_file:`, and
`context_file:` — mirroring an agent's `prompt`/`prompt_file`. The path is
relative to the pipeline file; give **only one** of each inline/file pair. Handy
for a long, reusable brief kept in its own Markdown file:

```yaml
task_file: docs/tasks/parse-ports.md
acceptance_file: docs/tasks/parse-ports-acceptance.md
context_file: docs/project-context.md   # shared brief, one place to edit
```

## Interactive planning

If a pipeline has a **`planner`**-templated agent, the plan stage is
**interactive by default** — a human shapes the plan before any code is written:

1. The planner posts its design and clarifying questions in the Omnigent UI
   session titled `<pipeline>/<run>/plan`.
2. You answer there, iterating with the planner. **Nothing downstream runs** —
   the runner waits until you reply **`APPROVED`** in that session, with no
   time limit: a run left overnight is still waiting in the morning. The wait
   ends on approval, on Ctrl-C, or when the planner session is deleted. A
   failed read is retried, so a server restart doesn't lose a waiting plan.
   The VM has a clock of its own: Omnigent's runner inside it shuts down after
   `runner.idle_timeout_s` of inactivity (1 hour by default). The launcher
   writes the server config's `sandbox.host_config` into each VM, so set
   `sandbox.host_config.runner.idle_timeout_s: 0` there to turn that off, or
   to the longest wait you want; the launcher still removes the VMs when the
   run ends.
3. What you approve is the planner's last message. When that is the whole
   plan, it becomes the *plan of record* exactly as written, shared with
   every builder and committed to the repo (below). When it isn't, such as a
   list of changes, the planner writes the plan out in full and you approve
   that too (see [Plan of record](#plan-of-record)). Every reviewer, the judge
   and the triage verifier get it too, after the task. They are told that
   where the plan and the task differ, the plan governs, because you approved
   it after the task was written. So a departure you settled in planning is
   never blocked on or raised as a dispute. A dispute is for what the plan
   didn't settle: a frozen test against the plan, or two parts of the plan
   against each other. In a per-module campaign each module's reviewers get
   that module's own plan.

The session itself tells you where things stand. The runner posts a notice card
(a neutral info card, which the planner never sees or answers) when the plan is
ready for your review, and again when you've approved and when the plan is
final. A card shows collapsed, so its one-line headline carries the point, such
as "Your move: reply exactly APPROVED when the plan is right"; open it for the
details. Omnigent v0.13.0 has no card headline and shows "Notice" instead, with
the same text inside.

So drive a planner pipeline **live** — don't fire it and walk away. To run
unattended instead, pass **`--no-interactive-plan`**: the planner's single-turn
output is used as-is with no human gate (useful for CI / automation).

**Pre-warm.** While you're answering the planner, the runner boots the downstream
**writer** VMs in the background (they take time to start, especially agy), so
the swarm is warm the instant you approve instead of cold-starting node by node.
`from:`-seeded writers are reseeded onto the upstream's committed tip before they
run, so they still land exactly one commit above it.

A flat planner that proposes two or more chunks turns the run into a campaign,
whose writers are named `<chunk>-<stage>` and can't use the pre-warmed ones. The
runner then frees those VMs and removes their clones (`--keep` keeps both), but
the boots were wasted. For a pipeline whose planner usually chunks, turn
pre-warming off:

```yaml
prewarm: false             # writers boot when they're first driven instead
```

The planner still waits for your approval; only the background boots are
skipped.

A `checks:` stage that names the plan runs when you approve, before the plan is
final. See [A plan check inside approval](#a-plan-check-inside-approval).

### Approval by digest

A run an agent starts is approved differently, with **`--plan-approval
digest`**. The agent cannot type in the planner session, and nothing in that
session says who typed a message, so a typed `APPROVED` does not count in such
a run. Talk to the planner there as usual; the plan is approved by a record
naming the digest of the exact plan:

- While the run waits, it publishes the planner's newest message beside the
  status record as `<run>.plan.md`, and its digest as `candidate_digest` in the
  status record. It publishes only once the planner has finished its turn.
- An approval is `<run>.approval.json` in the same folder:
  `{"version": 1, "digest": "sha256:<hex>", "phrase": "APPROVED"}`. The phrase
  may be `APPROVED AS IS` only after a plan check raised disputes.
- The run reads the record once the planner is idle, and removes it whatever
  it holds. It goes on only when the digest is that of the planner's newest
  message. If the planner wrote again after the plan was read, the approval is
  stale: it is refused, the reason is in `approval_refused` and in a notice in
  the planner session, and the run keeps waiting.
- The record must be a regular file, owned by the runner's user and writable
  by no one else. A link is removed, never followed.

Everything after the approval is as above: a rewrite or a plan check, and each
new version, needs an approval of its own. The notices in the planner session
still say "reply APPROVED"; in this mode that means approving through the
agent.

### Approval on GitHub

**A plan can also be approved by a review on GitHub, once it is final**, with
`--plan-approval github --plan-approver <id>`. An agent's own Omnigent account
can type in the planner session and answer an approval card, so in a run an
agent starts neither proves that you approved. A GitHub review does: GitHub
records which account wrote it, and the account the runner publishes with
cannot approve a pull request it opened.

- Planning works as above, in the planner session. Typing `APPROVED` sends a
  version to the plan checks, and `APPROVED AS IS` accepts one over their
  disputes. In this mode those words only steer the planning: they never start
  the build.
- Once the plan is final, the runner commits it to the module's plan path on
  the branch `plan/<run>/<stage>` (`plan/<run>/<module>-<stage>` in a
  per-module campaign) and opens a pull request for it with the publish
  token. A notice in the planner session, the console and the status
  record's `plan_pull` all give its link. Its description lists any disputes the
  plan was accepted over.
- Approve it on GitHub (Review changes, then Approve). The build starts only on
  a review that is an approval, by the account `--plan-approver` names (its
  numeric user id, which never changes), of the commit the runner pushed while
  that commit is still the pull request's head and its plan file is the final
  plan. Your latest review counts, as on GitHub: requesting changes after an
  approval withdraws it.
- To change the plan, choose Request changes and say what. Planning reopens in
  the planner session, and the planner is given what you wrote. Settle the
  changes there as usual; the changed plan goes onto the same pull request as a
  new commit, which needs a new approval.
- The runner then comments with a link to your review and closes the pull
  request. The plan itself ships with the code as its plan of record, and the
  commit that adds it names your review.
- It then deletes the plan's branch, since nothing reads it once the plan is
  approved: a resume checks the approval at the approved commit, which the
  closed pull request keeps readable. A branch someone pushed to after the
  approval is left, and so is one whose pull request could not be closed;
  either way a line says why. Runs before 2026-12-28 left their plan branches
  behind; delete those by hand.
- A resumed run whose plan is not yet approved finds the plan's open pull
  request and pushes to it again rather than opening another; a plan that
  changed needs a new approval.
- A resumed run whose plan was settled but never approved is not planned
  again. The moment the plan is final (its checks found nothing, or you
  replied `APPROVED AS IS`), and before it goes to GitHub, the run records
  which version that was, and the disputes it was accepted over. A resume
  opens the planner session with a notice saying so, and puts that version
  up for approval as usual. A request for changes there goes to the planner
  with the plan in full, and its versions number on. Runs from before this
  record are covered when every check of the plan has a last round with no
  dispute whose turn holds the newest version's exact text, since a plan
  check is given the whole plan. A plan accepted as is before the record
  can't be proven that way, and is planned again. Until 2026-12-27 a resume
  always planned again: a plan agreed and checked over an hour, then refused
  at GitHub on its way to approval, had to be planned from scratch.
- A resumed run whose planning finished builds on the plan it saved, without
  asking again. Before any VM it checks that plan's approval on GitHub once
  more: your latest review of the plan pull request must still be that
  approval, by the account `--plan-approver` names, and the plan file at the
  approved commit must be the saved plan. Otherwise, or when the run saved no
  approval (it was planned in another mode), the resume is refused: start a
  fresh run. Plans of modules already published are not checked.

With `scripts/run-runner.sh`, set `OMNI_PLAN_APPROVAL=github`, and
`OMNI_PLAN_APPROVER` to the approver's numeric id.

Your numeric id is the `id` in `gh api users/<login>`. The runner refuses to
start when the publish token acts as the approver, since anything holding that
token could approve as you; when it cannot tell whose the token is; when the
publish target is not on GitHub; and when
the pipeline's first stage is not its planner, on its own, since a pipeline
with no planner would build with no approval, and a stage ahead of the planner
would run before it. A token that says which user it acts as is held to that
check; a GitHub App's installation token, which cannot, passes, since an App is
never a person (see [Publishing as a GitHub App](#publishing-as-a-github-app)).

#### What the approval protects

The approval proves that you approved only while no agent can act as you on
GitHub, and no agent can change what the runner checks. Keep each of these
true:

- **No agent can reach a credential of the approver's account** that may
  review pull requests: a token, a `gh` login or a browser session. One is
  enough for an agent to approve its own plans. The runner cannot check this
  for you. An account other than the approver's is no help to an agent while
  the approver is fixed, since only the approver's review counts.
- **No agent chooses the runner's flags or environment.** Whoever starts the
  runner chooses `--plan-approval` and `--plan-approver`: an agent that can
  name the approver, and holds a token of any second account, names that
  account and approves with it. The runner also believes what `gh` tells it,
  so an agent that can set its `PATH`, its `gh` configuration, a proxy or a
  certificate bundle can fake a review. When agents start runs, they start a
  unit whose command and environment file belong to root, and give it nothing
  but a run id.
- **No agent chooses the pipeline.** The pipeline file says which stage plans,
  what the build runs and where its VMs may connect. The runner's check on the
  first stage stops a build ahead of the approval, but an agent that can edit
  the file can still change what the build does once you approve. Read it
  with `--pipeline-in-repo` (see
  [The pipeline and the code from GitHub](#the-pipeline-and-the-code-from-github)),
  never from a checkout the agents write to.
- **No agent can resume a run, or change its state.** A resume checks each
  finished plan against its approval on GitHub, but the run's state says which
  stages finished and what the build has done so far. Keep the run's state,
  and the means to resume it, to the runner's own user.

What an approval does not do:

- It approves the plan, not the code. Reviewers check the build against the
  plan, but nothing makes the code follow it. Review the code's pull request as
  you would any other, and protect the base branch with a rule that needs your
  review, so that even the publish token cannot land code without you.
- The plan is an agent's writing. Read all of it, as you would code: a long
  plan can bury an instruction.

### Plan of record

**Each plan you approve is a numbered version, kept exactly as written.** Your
approval is of the planner's last message, and the planner template asks it to
make that message the complete plan:

- **An approval of a whole plan** makes it the next version, unchanged. Nothing
  rewrites it.
- **An approval of exact edits** to the newest version, which is how the planner
  proposes changes after a check, makes the next version: the runner applies
  exactly those edits, and every passage they don't touch stays byte for byte.
  An edit whose text isn't in the plan exactly once, or two edits that change
  the same text, are refused. Nothing changes, the planner is told why, and you
  approve again once it has posted them again. The runner never guesses which
  passage an edit meant.
- **An approval of anything else** (a list of changes, a question) has the
  planner write the whole plan out once more. You haven't seen that text, so a
  notice shows it, with every change from the version before, and it waits for
  your `APPROVED` before anything checks it. Talk to the planner instead and
  your next approval starts over. A rewrite identical to the version before is
  reported as such, and nothing changes.
- **Every version you accept** gets a notice with every change from the version
  before it. Each one, and its diff, is saved in the run folder as
  `plans/<plan stage>/v<N>.md` and `v<N>.diff`.
- **The history is committed beside the plan** at publish, as
  `docs/plans/<name>-history.md` (per module: `<name>-<module>-history.md`).
  It lists every version, how it came to be (approved as written, a rewrite
  you approved, or edits you approved), its size and its SHA-256, then the
  diff from each version to the next. The plan committed beside it is the last
  version, so any earlier one is the plan with the later diffs undone, and its
  digest confirms it. The versions are kept in the run state, so a module that
  publishes after a resume still commits its history.

Until 2026-11-30 every approval was followed by a rewrite of the whole plan
that nobody saw, and that rewrite was what got checked and built. A decision
agreed in an earlier round could drop out of it without anyone noticing.

The rewrite turn tells the planner to carry every artifact it produced forward
**verbatim** — diagrams, DDL, table definitions, worked examples. A
conversational planner (agy, typically) sometimes answers it with an
acknowledgement, *"the plan is approved and frozen"*, instead of the plan. The
runner never takes such a reply as the plan: it recovers the last plan the
planner wrote in the session, says that it did, and shows you that text to
approve.

When a planner runs, its approved plan, the last version, is committed to the branch
being published as **`docs/plans/<name>.md`** — a `docs: add plan of record`
commit made just before publish — so the approved design travels with the code in
the PR. Override the path with the top-level **`plan_artifact:`** key. Skipped
when `publish: none` (nothing is published).

### A candidate whose review cannot converge

When competing writers each have their own review stage, a review that spends
its round budget without consensus **withdraws its candidate** instead of ending
the run. The rest of the field carries on to the judge. This holds whether the
reviews are top-level stages, as in `examples/full-cadre` and
`examples/per-module`, or grouped under `parallel:`. A withdrawn candidate is
never judged.

- **One candidate left:** it is selected without booting a judge, and the
  selection is recorded as **uncontested**, not as a judgment.
- **More than one left:** the judge chooses among them as usual.
- **None left:** the run ends `blocked` at the review that withdrew the last
  candidate.

Either way the selection record and the pull request name each withdrawn
candidate, its review, and how many rounds it took. A review with no competing
candidate, such as the final review of a refactor, still blocks the run at once.

### The judge's selection, and the implementation that lost

A judge picks ONE candidate and only that branch publishes. Two artifacts keep
the rest of the story, because otherwise the choice and the losing work both
vanish with the run:

- **`docs/plans/<plan>-selection.md`**, committed beside the reviewer reports:
  which candidates were compared, which won, what the judge said, and the
  judge's reasoning in full. The pull request carries a `## Selection` summary
  of the same. The value is the SERIES — one entry says nothing, ten tell you
  whether a second writer earns its microVMs.

  The record distinguishes what the judge **stated** from what actually shipped.
  When a reply carries no usable `SELECT:` line, the runner asks the judge once
  more. If the second reply has none either, the run **halts** without choosing:
  the candidates' branches stay on the hub and their reviews stay in the run
  state, so a human can pick one and resume. The runner never ships a candidate
  because of its position in `needs`. Runs from before this change fell back to
  the first candidate, and their records still mark such a pick as an absent
  decision, not a preference.

- **The losing branch itself**, as a git bundle under
  `<canonical_root>/_retained/<pipeline>/<run>/<node>.bundle`. It is complete,
  reviewed and test-passing — an independent implementation of the same frozen
  contract — and the run hub holds the only copy until teardown deletes it.
  Deliberately kept OUTSIDE `worktree_root`, since everything the launcher
  removes is constrained to that root, so no teardown can sweep it. Filed under
  the pipeline's name, so two pipelines with a run of the same id never
  overwrite each other's bundles. The selection record and the pull request name
  it relative to the canonical root (`_retained/<pipeline>/<run>/<node>.bundle`),
  since both are published; the console line names the full path.

  A delta against the base branch, so it is small (hundreds of bytes, not the
  repo). Restore one with:

  ```bash
  git fetch <bundle> refs/heads/pl/<run>/<node>:refs/heads/loser
  git diff main loser
  ```

  Nothing ever deletes these — prune by hand when a run's comparison data stops
  being interesting.

### The planning session record

The plan of record is a **summary**, and every rewrite drops what the last one
made redundant. Observed live: a module's design draft carried a mermaid diagram
and nine SQL blocks; the revision that superseded it carried four and no diagram
— and the revision is what would have reached the repo.

So the planner's **whole conversation** is committed beside it, as
**`docs/plans/<name>-session.md`** (per module:
`docs/plans/<name>-<module>-session.md`): every draft, the questions it asked,
your answers, and the artifacts that did not make it into the final plan. The plan
stays the canonical design; the session is the reasoning behind it, including the
alternatives that were rejected and why.

It records **messages only — never tool calls or their output.** A tool result
can carry file contents, environment, or command output from inside the VM, and
this file goes into your repository; what the human and the planner said to each
other is the design record, the rest is machinery. Best-effort throughout: an
unreadable session or a git error skips the file rather than failing a publish.
The plan's version history (see [Plan of record](#plan-of-record)) is committed
beside it the same way.

## A contract check before the writers

The tests stage writes the contract both writers build against. Until a reviewer
reads the brief and the suite side by side, after both writers have finished,
nothing checks it can be met. A `checks:` stage does that first:

```yaml
- { id: tests, run: tdd, write: true, needs: [plan] }
- { id: check, run: checker, checks: tests, needs: [tests] }
- id: implement
  parallel:
    - { id: impl-a, run: impl_a, write: true, from: tests, needs: [plan, check] }
    - { id: impl-b, run: impl_b, write: true, from: tests, needs: [plan, check] }
```

Its agent (the `contract-checker` template) gets the brief, the acceptance
contract, the plan the tests were written from, and the list of files the tests
stage changed. It runs once, read-only, on the tests branch, and runs the suite
against the unmodified tree.

- **Stops the run** (`DISPUTED:`): two tests that can't both pass, a test that
  contradicts the brief or the acceptance contract, or a brief that contradicts
  itself. It never sends work back to the tests stage: asked to resolve a
  conflict, that stage tends to weaken a test.
- **Recorded, run continues** (`FINDINGS:`): a test the tests stage added that
  already passes before anything is built, a test that checks source text or file
  layout instead of behaviour, and a requirement no test covers. The count is
  printed as `[check]`.

Its reply is recorded beside the reviewers' reports, so its findings go where
theirs do: the reviews record and the findings ledger on the published branch,
and the `verifies:` stage if the pipeline has one. When it disputes, the run
stops, and its reply is in the run directory under `turns/`. In the pull
request's list of reviewers it isn't counted as a vote, since it read the
contract rather than the branch.

Its report never reaches the writers as design context, and its VM is freed when
the stage completes. The halting rules are in its turn as well as in the
template, so a checker given its own `prompt` still stops on a contract that
can't be met.

**A pass has to be said.** A check's report must end with a line reading exactly
`CHECK COMPLETE`. A reply with no `DISPUTED:` line and no `CHECK COMPLETE` is
unfinished, not a pass. Seen live: a checker ended its turn to wait for a
background `cargo test`, and that waiting message was recorded as a pass. A
check that ends its turn on background work it started is waited for, not
asked (see [Background work](#background-work)). An unfinished check with
nothing left running is asked once to finish. If its answer still has
neither, a contract check stops the run, and `--resume` runs it again. A reply
with a dispute is never asked again, finished or not, because the claim stops the
run either way. On `--resume`, a contract check recorded as complete whose reply
never ended with `CHECK COMPLETE` (one an older launcher let through) runs again.

Loading the pipeline refuses a check that couldn't do its job in time. That's
one that:
- names anything other than a tests stage (a writer on the `tdd-writer`
  template, or one that sets `tests_only: true`);
- doesn't list that stage in `needs`;
- runs more than one agent;
- also sets `write`, `gate`, `on_block`, `selects` or `verifies`;
- or isn't in any writer's `needs`, which would let it run beside the writers.

### Two checkers from different providers

One model's blind spot is often another's catch, so a pipeline that has to find
every contract that can't be met can run two checkers on different harnesses.
Put them in one `parallel:` block, and list both in each writer's `needs`:

```yaml
agents:
  checker_claude: {template: contract-checker, model: claude-fable-5-1, effort: max}
  checker_codex:
    template: contract-checker
    harness: codex-native
    model: gpt-6-astra
    effort: xhigh
stages:
  - { id: tests, run: tdd, write: true, needs: [plan] }
  - id: checks
    parallel:
      - { id: check-claude, run: checker_claude, checks: tests, needs: [tests] }
      - { id: check-codex,  run: checker_codex,  checks: tests, needs: [tests] }
  - id: implement
    parallel:
      - { id: impl-a, run: impl_a, write: true, from: tests, needs: [plan, check-claude, check-codex] }
      - { id: impl-b, run: impl_b, write: true, from: tests, needs: [plan, check-claude, check-codex] }
```

The `parallel:` block matters. Both checkers run at once, and the run waits for
both before it stops. When both dispute, the error carries one checker's claims
and the console prints the other's (`[parallel] checks: … also failed`), so
neither is lost. A checker that didn't dispute still has its findings recorded.
Listed one after the other instead, a dispute from the first would stop the run
before the second had looked. On `--resume`, only a checker that disputed runs
again.

## A plan check inside approval

A plan makes claims about the code it builds on: this function takes these
arguments, this limit is in characters, these two values are comparable. The
planner checks them by reading, and isn't allowed to run anything. A wrong claim
is found when the tests are built on it, or by a reviewer later. A `checks:`
stage that names the plan stage checks those claims before the plan is final:

```yaml
agents:
  plan_checker: {template: plan-checker, model: claude-fable-5-1, effort: max}
stages:
  - { id: plan, run: plan }
  - { id: plan-check, run: plan_checker, checks: plan, needs: [plan] }
  - { id: tests, run: tdd, write: true, needs: [plan] }
```

Its agent (the `plan-checker` template) gets the version of the plan you approved, the brief
and the acceptance contract, on a read-only copy of the tree the plan was
written against: the same commit its planner started from. For every claim about existing code it runs a command and reports the claim, the
command and its output. It also reads the plan's sections against each other.
Whether the design is right isn't its call.

**It runs inside the approval, not after it.** When you reply `APPROVED` to a
version of the plan, that version is checked. A notice card in the session says
so while the check runs, which takes a few minutes. The checker is told which
version it reads. On a re-check it also gets every change since the version it
checked last: it still reads the whole plan, since a change can contradict text
it didn't touch. Both are part of its turn, so the reviews record keeps them
beside its report.

- **No dispute:** the plan is final. Every claim that held is listed in the
  check's record under `CLAIMS CHECKED:`, so the approval isn't taken on trust.
- **A false claim, or two sections that contradict each other:** a notice says
  how many problems were found. The checker's report then goes to the planner,
  marked as coming from the pipeline, with the version that was checked and
  the format for an exact edit. The planner proposes each fix as an edit: a
  passage and what replaces it (`FIND`), or a whole section by its heading
  (`SECTION`). Once the planner has replied, a "Your move" notice gives the two
  replies and what each does. The console prints the claims too. Approval
  reopens. Settle each dispute with the planner until its last message holds
  every edit you agreed, then reply:
  - **`APPROVED`:** the edits are applied and the result is checked again, with
    the checker told what changed. If the planner's last message is a whole
    revised plan instead, that is checked; if it is anything else, the planner
    writes the plan out and you approve that first.
  - **`APPROVED AS IS`:** the plan is accepted without another check, and
    nothing is rewritten: the edits applied when the planner's last message
    holds any, the revised plan when it is one, the rewrite you were shown when
    you approve that, and otherwise the version just checked. Use it when the
    checker is wrong. The disputed round stays in the reviews record.

  `APPROVED AS IS` only means something after a dispute. On the first approval
  the plan is always checked.
- **Unattended planning** (`--no-interactive-plan`): nobody is in the session to
  settle a dispute, so a dispute stops the run before the tests are written.

The checker never argues with the planner; you decide. Nothing waits on the
check stage in `needs`, because it has run before the plan stage completes.
Several plan checks in one `parallel:` block run side by side, as with
[two contract checkers](#two-checkers-from-different-providers), and any one's
dispute reopens approval. In a per-module campaign each module's plan is
checked in that module's approval, on the campaign tip that module's planner
designed against (see [Threading](#campaigns--build-in-sequence-one-chunk-at-a-time)).
In a flat campaign, where one planner plans every module up front, the plan is
checked once, in its approval, and no module checks it again. Before this, each
module ran its own copy of the plan check on the shared, approved plan with
nobody in the planning session, and one stopped a campaign on two claims the
approval's check had passed.
Each round is recorded beside the reviewers'
reports, `NO DISPUTE` or `DISPUTE RAISED`, and never reaches the writers as
design context. If the plan stage finished in an earlier attempt and the check
didn't, `--resume` runs the check on the finished plan, and a dispute stops the
run.

A plan check must also end its report with `CHECK COMPLETE`, as a contract check
does. One that still hasn't after being asked once counts as a problem
("did not finish"): approval reopens with that in front of you, or, unattended,
the run stops. A plan check recorded as complete is never re-run on `--resume`,
because you accepted that plan.

## A security scan before publishing

A `scans:` stage runs Anthropic's `claude-security` Claude Code plugin over
the branch about to ship, once per module, after that branch's review:

```yaml
- { id: refactor, run: refactorer, write: true, from: judge, needs: [judge] }
- { id: review-r, run: [bugs], needs: [refactor], gate: consensus, on_block: refactor }
- { id: scan, run: sec, scans: refactor, needs: [review-r], on_block: refactor }
```

```yaml
image:
  from: ghcr.io/omnigent-ai/omnigent-host:v0.20.0
  setup: |
    ...
  claude_plugins:
    - claude-security@claude-plugins-official
```

Its agent must be a Claude agent, and the pipeline's image must install the
plugin (see [A prebuilt toolchain image](#a-prebuilt-toolchain-image)). The
scan is the plugin's own: inventory, threat model, research, then a panel that
votes on each candidate finding. It isn't a reviewer's reading of the diff.
With a scan doing that job, the review before it can be the bugs reviewer
alone.

Each round gets a fresh writable clone of the writer's branch, because the
plugin writes its report into the checkout. The agent's turn asks for:

```text
/claude-security:claude-security scan changes --base <commit> at <effort> effort and do not prompt me. I know that it may use a lot of time and tokens and I approve that.
```

`<commit>` is where the module started: the base branch, or in a campaign the
campaign branch's tip when the module began (the previous module's winner).
The scan covers only this module's changes. `<effort>` is the stage's
`scan_effort`: `low`, `medium` (the default) or `high`. The plugin doesn't ask
before a scan when the request names the cost, as this one does. An
unattended session can't answer a question.

The stage acts on the plugin's results file,
`CLAUDE-SECURITY-<timestamp>/CLAUDE-SECURITY-RESULTS.jsonl` in the clone, not
on the agent's reply. The reply a session captures can be the plugin's
opening note rather than its summary.

- **Critical or High** blocks. Those findings go to the `on_block` writer
  with the file and line, the exploit, and the recommended fix. Then every
  review stage in the scan's `needs` runs again, since the fix changed code
  they approved, and then the scan. Past the round cap the run stops for you.
  Triage then re-checks each one against the shipping branch, as it does a
  reviewer's blocking report: a fix that made the symptom go away rather
  than the cause passes a re-scan just the same.
- **Medium and Low** don't block. They are the scan's findings, one line each
  tagged `[security-medium]` or `[security-low]`, and go where a reviewer's
  findings go: triage (a `verifies:` stage) checks them against the
  shipping code, and the reviews record keeps them. Only the scan's **final
  round** files them as issues (or adds them to the findings ledger when the
  pipeline doesn't publish a pull request): an earlier round describes code
  the writer has since changed, and the final round reports again whatever
  still applies.

**Labels.** A scan finding filed as an issue carries `finding` and
`security-critical`, `security-high`, `security-medium` or `security-low`.
The run creates any of those four labels the publish repo is missing before
it files. It never overwrites one that exists, so colours you set stay. A
Critical or High finding that triage re-checks and finds still reproducing is
filed with the most severe level in its round, because triage restates a
blocking report's claims in its own words and they can't be matched to the
plugin's findings one to one. If the labels can't be created, the run says so,
and an issue GitHub refuses a label on is filed without labels rather than
lost.

Every round is recorded in the run directory under `reviews/` as
`<stage>-<agent>-r<round>.md`, with every finding it reported, and in the
reviews record committed on the published branch. So a Critical the writer
fixed in round 1 stays on record beside the clean round 2 that followed.

**The plugin's own report is kept too.** Each round's report folder holds the
results as Markdown, JSONL and SARIF (SARIF 2.1.0, which GitHub code scanning
and SARIF viewers read), plus a revision stamp naming the commit scanned, the
effort and the severity counts. Those four files are copied out of the clone as
soon as the round ends, before the next round replaces it, into the run
directory under `security/<stage>/r<round>-<timestamp>/`. At publish they're
committed beside the plan and its reviews record, one folder per round:

```text
docs/plans/<name>-security/README.md
docs/plans/<name>-security/r1-<timestamp>/CLAUDE-SECURITY-RESULTS.md
docs/plans/<name>-security/r1-<timestamp>/CLAUDE-SECURITY-RESULTS.jsonl
docs/plans/<name>-security/r1-<timestamp>/CLAUDE-SECURITY-RESULTS.sarif
docs/plans/<name>-security/r1-<timestamp>/CLAUDE-SECURITY-REVISION-<sha12>.json
```

**The summary.** `README.md` in that folder, which GitHub shows when you open
it, is written after the module's findings are filed, so it can link the
issues. The pull request links it. It has:

- **Every round:** passed or blocked, the count at each severity, and a link
  to the round's report folder.
- **Every Critical and High finding:** where it is, the rounds that reported
  it, and the round from which it was no longer reported. Under that, what
  triage concluded when it re-checked each blocking round against the code
  that shipped: each claim's verdict with the issue it became, "no
  conclusion", or "not re-checked" when the pipeline has no `verifies:`
  stage.
- **Every Medium and Low finding of the final round** and what became of it:
  filed (the issue link), withheld by triage (its verdict and reason),
  already tracked by an earlier run, or recorded in the findings ledger when
  the pipeline doesn't publish a pull request. A Medium or Low reported only
  by earlier rounds is listed as not filed.

A finding is followed from round to round by the plugin's own finding id,
which it keeps the same from scan to scan, or by file and title when a finding
has none.

In a per-module campaign the folder is `<name>-<module>-security/`, beside
that module's plan. The plugin's own `.gitignore` in the folder (`*`) isn't
copied, or the files would never be committed. The plugin replaces any
credential it finds in these files with `[REDACTED]`, but it calls that a best
effort, so read them in the pull request before merging, and keep them out of
a public repo: an unfixed Medium or Low finding is committed with its exploit.

The clone belongs to the agent, so nothing in it is taken on trust. A report
folder or file that's a symlink, a file that isn't a regular file, one over
16 MiB, or one that isn't UTF-8 stops the run instead of being read. A link
could point at any file on the host, which would then be committed. A scan
that writes no results file, or one that can't be read, also stops the run,
and its turn is in the run directory under `turns/`. The scan's VM is freed
as soon as each round's report is read.

Loading the pipeline refuses a scan that couldn't do its job. That's one that:
- names a stage that isn't a writer, or doesn't reach that writer through
  `needs` (it could scan before anything was written);
- sets `on_block` to any writer other than the one it scans;
- runs more than one agent, or an agent that isn't Claude;
- also sets `write`, `gate`, `selects`, `verifies` or `checks`;
- sets `scan_effort` to anything but `low`, `medium` or `high`, or sets it on
  a stage that doesn't scan;
- or is in a pipeline whose image doesn't install `claude-security`.

## Campaigns — build in sequence, one chunk at a time

One run, one impl turn (~30-min budget) can't converge on a whole component. A
**campaign** splits the work into ordered, turn-sized chunks and runs the build
cycle **once per chunk**, each building on the last. Chunks thread through one
accumulating hub branch and each publishes **separately** to
`pipeline/<run>-<chunk>` (or its own draft PR). A block in one chunk stops the
campaign there — the chunks that already shipped stay shipped. There are two ways
to get the chunk list:

- **Flat (planner-proposed).** Give the pipeline a single `task:` and a `planner`.
  On approval, the planner ends its plan of record with a machine-readable
  `SUBTASKS:` block (`- [<id>] <goal>` per line); the runner parses it and loops
  the **build** stages per chunk, under one shared plan of record. Engages at ≥2
  proposed subtasks; 0–1 is the ordinary single pass. Use this when the
  decomposition is the planner's call.

- **Per-module (you supply the list).** Set **`subtasks:`** (inline
  `[{id, title}, …]`) or **`subtask_file:`** (a file of `- [<id>] <title>` lines)
  in the config. Now the runner loops the **whole** pipeline — including its
  planner — once per module: each module's planner runs **in-loop**, interactive
  (it blocks on your `APPROVED` **per module**), designing that module against the
  **frozen** prior modules, and its design feeds that module's single TDD writer
  (**one build cycle per module** — the module's work breakdown becomes its
  tests). Each module commits its own plan to `docs/plans/<name>-<module>.md`. Use
  this when you already know the modules and each deserves its own design pass.
  See [`examples/per-module/`](../examples/per-module/).

**Threading.** Chunk 0 seeds from the base branch; each later chunk's entry
node(s) seed `from:` the campaign tip (the prior chunk's winner), so module N is
built against modules 0…N-1. A chunk's winner (the judge's selection, else its
last writer) is aliased onto the thread and published. Node ids are namespaced
per chunk (`pl/<run>/<chunk>-tests`, …) so branches never collide.

A plan check reads the same tree as the planner it checks, in every module: the
base branch for chunk 0 and the campaign tip after it. That holds for a re-check
after a dispute, and for a `--resume` that runs only the check. Before this, a
later module's check was cut from the base branch, so it reported the earlier
modules' work missing and checked the plan's claims about that work against code
without it. A contract check reads the tests branch it checks.

### What a module's planner knows about the others

Each module is planned in its own session, so nothing crosses between them by
accident. Three things are threaded deliberately:

- **The whole module table.** Every per-module planner is shown the full
  ordered list with its own row marked, and told the others are built in their
  own runs. Without it a planner sees only its own one-line scope and
  reasonably designs its neighbours' work into its module — which then gets
  frozen into that module's test suite.
- **The earlier designs.** Each module's approved plan is committed to
  `docs/plans/<name>-<module>.md` on its branch, so the campaign thread carries
  them into every later module's worktree; later planners are pointed at the
  directory and told the designs are binding.
- **A decisions ledger.** A module's planner is asked to end its plan with a
  block headed `DECISIONS FOR LATER MODULES:` listing anything it settled that
  **constrains** later work — a contract another module consumes, a convention,
  a rejected alternative, an agreement reached with you. The runner parses it,
  inlines the accumulated ledger into every later planner's turn as binding,
  and commits it to `docs/plans/<name>-decisions.md`, which threads forward. So
  a decision you make once, in module 0's session, is not re-litigated in
  module 3 — and you get one reviewable document rather than reconstructing the
  reasoning from N separate plans. A publish only **adds** to that document: it
  inserts the module's decisions just before `# Raised by review` and its
  reviewers' referrals at the end, and leaves everything already there, your
  own edits included, byte for byte. A module whose sections are already there
  (a resume, say) adds nothing. The next run reads both the decisions and the
  referrals back, so every later planner sees every earlier module's. Only
  reviews of code that ships can refer anything on: a review of a candidate the
  judge did not pick, or of one withdrawn before judging, describes code no
  later module will see, so the run leaves its referrals out and says so.

Decisions you already know before the run starts belong in the shared brief
(`task_file`) instead — the ledger is for what emerges *during* a module.

**A chunk's VMs *and* worktrees are reclaimed when it publishes.** Both are
dead weight by then: its work is committed to a hub branch and pushed, the next
chunk seeds from the hub rather than from any clone, and a resume skips a
completed chunk wholesale. Holding the VMs would cost one per node per chunk
for the whole run (a 6-module full cadre peaks at ~72 live microVMs); holding
the clones makes DISK cumulative — 2.2-26 GB per writer node for a compiled
language, which ran a host out of space two modules into a six-module run. That
failure does not surface as a disk error, but as guest filesystems remounting
read-only.

So a campaign's footprint is **one chunk's worth at a time**, and the
[disk preflight](../README.md#disk-requirements) sizes against that. Branches
are never touched — the hub is the durable artifact, and every reclaimed clone
is reproducible from it. `--keep` opts out and holds everything, and reclaiming
happens only AFTER the chunk's completion is persisted, so a crash in between
leaves a resume that skips the chunk anyway.

Campaigns are long, expensive jobs (the full cadre × N chunks, pausing for
approval per module) — drive them **live**.

## Resuming a run

A pipeline run is long and mostly unattended, so losing one to a single
late failure is expensive — especially when a human already sat through a
planning gate. Two things make that recoverable.

**Work is never discarded because a turn failed.** A writer's tree is committed
to its node branch even when the turn errors, tagged `partial work (turn did
not complete)`. Without this a timeout throws away everything the agent wrote:
the commit step comes *after* the turn, so a stage that produced a complete
test suite and then overran its budget would leave an empty branch and a full
worktree.

**A writer whose turn was lost gets one more.** A turn is lost when it failed
with no error from the agent (`failed: None`), its runner went offline, or its
stream dropped. The runner commits the partial work, frees that VM, waits 90
seconds, and drives the stage again on a fresh VM mounting the same worktree. A
turn that ran out of time, or where the agent reported an error, is not
retried: a second attempt would spend a second full turn budget on something
likely to fail the same way. Nor is a turn under `--keep`, or one whose VM
could not be freed, since two agents would then be writing into one tree.

**Ctrl-C stops the run at once.** Only the runner's main thread sees Ctrl-C.
In a stage that drives several nodes at once (competing writers, or a stage's
reviewers), the runner used to wait for every turn still running to finish,
up to the turn timeout, before it stopped anything. Now it stops at once:
- it records each turn still running in `<run>/turns/`;
- it starts no new turn or VM, so a node whose session disappears doesn't
  retry on a fresh VM;
- it disposes the run's VMs and stops the agy harvester;
- it exits with status 130, without waiting for the turns still in progress.

Every stage recorded as complete stays complete, so `--resume` reruns only the
stage that was interrupted. Press Ctrl-C once: a second one cuts short the
turn records and cleanup.

**A VM that never started is launched again, apart from that retry.** On a busy
host, a VM's runner can miss the server's 30-second connect window, and the turn
fails with `runner_unavailable` before anything runs. A reviewer or writer gets
up to three launches for that, each after the same 90-second wait, without
spending the retry kept for a turn that actually ran.

**A rejected credential is named, not retried.** When any turn fails, the runner
looks for an authentication failure in the turn's own error and, failing that,
in the tail of the runner log inside that VM. Claude reports one in the turn's
error ("Failed to authenticate. API Error: 401 ..."). Codex's shows up only in
the runner log (`401 Unauthorized`, a token that "could not be refreshed"). When
one is found, the error says so and names how to renew that harness's
credential. A harness with a dead credential otherwise fails as one that never
started, with no pane to read. Such a turn is never retried, since a fresh VM
would fail the same way.

**A usage or rate limit is named too.** When a failed turn's error, or the
session's last error, reads like a usage or rate limit (a 429, "usage limit",
"quota" and the like), the error says so and names where that agent's limit
lives: the ChatGPT account for Codex, the Google account or `agy_gcp_project` for
agy (Gemini 4 Argon has its own weekly quota), the Claude plan for Claude. Then
`--resume` the run once the limit has reset. The agent's reply and screen aren't
checked, since they contain the task itself, where those words can be the subject.
Like any turn that failed with an error, it isn't retried: the limit would still
be spent 90 seconds later.

**A run that does not finish keeps its directory.** Teardown always disposes the
microVMs — they are expensive and useless once the process ends — but the run
directory holds the hub clone with every node branch, plus `state.json`, and
that is the only copy of what a resume reads. It is removed only after a clean
finish; a failure or a blocked gate preserves it and prints the path. (Before
this, only `--keep` prevented the deletion, which made resume-after-failure work
by accident: a run that died standing up one session took a finished module's
plan, tests, and both implementations with it.)

**Each pipeline's runs have their own folder**, so two pipelines can each have
a run of the same id: a run's files live in
`<worktree_root>/runs/<pipeline>/<run>/`, and its sessions are titled
`<pipeline>/<run>/<node>`. A run started before this layout keeps its folder
directly under the worktree root, and `--resume` continues it there. A runs
folder that already belongs to something else, such as an old run or a swarm
named `runs`, is refused, since removing it would take every run with it. A new
run whose folder already exists is refused at once, before any preflight:
`--resume` continues that run, or pick another `--run-id`.

**Bookkeeping is checkpointed as the run advances**, to `<run>/state.json` —
which stages finished, the approved plan of record, judge selections, campaign
position, published chunks. It lives in the run directory, never the repo, so
no node commits it and no agent sees it.

Then resume with the same run id:

```bash
python -m sbx_omnigent.runner -c my-pipeline.yaml --run-id discover --resume \
  --canonical-root ~/sbx-canonical --worktree-root ~/sbx-worktrees
```

The runner reuses the existing hub, skips every stage already recorded
complete, re-cuts only what is left, and skips campaign chunks already
published. A stage that failed is re-cut **from its own branch**, so the agent
picks up its partial work instead of starting over.

**A resume cleans up after the attempt it continues.** `--keep` plus `--resume`
leaks by construction: the earlier process deliberately kept its microVMs, and
the resuming process starts with an empty session list, so nothing it owns would
ever dispose them — not at a chunk boundary, not at teardown. They would hold
disk for the whole continued run, on top of the VMs it stands up itself
(observed live: 12 microVMs from a finished module still up eight hours later,
on a host at 100% capacity). So the state file records session ids **for
disposal only** — never reattached to, since a session belongs to a VM a later
process cannot drive — and a resume tears them down before it starts. Pass
`--keep` again to keep them, and it says so rather than silently leaking.

**A resume after a failed push publishes the module again without repeating
anything.** Every issue the first attempt filed carries a marker: a finding its
id, a summary its run, module and kind. The resume files none of them again,
and the pull request it opens lists all of them, whichever attempt filed them.
An issue an earlier *run* filed is not filed again either, but this run's pull
request doesn't list it. The records the first attempt committed (the reviews,
the judge's selection, the security summary) are found already on the branch
and still linked from the pull request and the issues.

A stage counts as complete only when its whole stage finished — never merely
"has a branch", since a pre-warmed writer has a branch before it has ever run.
Incomplete nodes are deliberately not restored, so nothing downstream can
inherit from a stage that never finished. Resume refuses outright when there is
no state file (a run predating this, or whose directory was removed) or when
the state was written by a different `RUN_STATE_VERSION` — better to start
clean than to resume from something misread.

**A resume only continues its own pipeline's run.** The state records the name of
the pipeline that started the run, and a resume from any other pipeline stops
before it reclaims anything: the reclaim disposes the microVMs the state lists,
which in another pipeline's run are that run's live VMs. Per-pipeline folders
already keep new runs apart; this covers runs from before them, which share one
folder, and a pipeline that was renamed. Resume it with its own pipeline file,
or give the new run a different `--run-id`.

## Turn timeout

Each agent turn gets `turn_timeout` seconds (default 1800). Raise it for a
pipeline whose stages stop and ask you questions — **that wait is spent inside
the turn's budget**, so a stage that asks one clarifying question can exhaust
30 minutes on human response time and be killed while still working:

```yaml
turn_timeout: 3600      # seconds; --turn-timeout overrides it
```

## A prebuilt toolchain image

**Install the toolchain once, not in every VM.** Without this, each coder,
reviewer and gate starts from the bare host image and installs the same
toolchain. Observed on a live Rust campaign: the gate spent 12 min 52 s on setup
before its command started, and paid it again on every attempt; three cargo
tools were compiled from source each time; and each agent VM held its own 4 GB
Rust toolchain.

Declare the toolchain under `image:` and the runner builds it into a local sbx
template the first time a run needs it. Every agent VM and the gate then boot
from that template, which takes about a second.

```yaml
image:
  from: ghcr.io/omnigent-ai/omnigent-host:v0.20.0  # the host image your server runs
  setup: |                     # SHELL, run once as root in a throwaway sandbox
    export DEBIAN_FRONTEND=noninteractive
    apt-get -o DPkg::Lock::Timeout=600 update
    apt-get -o DPkg::Lock::Timeout=600 install -y build-essential pkg-config
    curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs \
      | sh -s -- -y --profile minimal --default-toolchain <version>
    . "$HOME/.cargo/env"
    cargo install --locked cargo-llvm-cov@<version> cargo-audit@<version>
  cpus: 4                      # optional — the build sandbox's size
  memory: 8g                   # optional; the host's VM budget charges it
  timeout: 3600                # optional — seconds the setup may run (default 3600)
  claude_plugins:              # optional — Claude Code plugins installed on this
    - claude-security@claude-plugins-official  #   host, copied in (see below)
```

**Claude Code plugins come from the host, not the network.** The VMs can't reach
the plugin marketplaces' hosts, so `claude_plugins` names plugins already
installed on the host where the server and runner run (`claude plugin install
<name>@<marketplace>`). A runner given `--sbx-service` has the
[sbx service](CLOUD.md#the-sbx-service) build the image, so its plugins are
the ones installed for the user the service runs as. For each one, the build copies the host's installed
copy (recorded in `~/.claude/plugins/installed_plugins.json`) into a local
marketplace, `omni-sbx-plugins`, copies that into the build sandbox, and runs
`claude plugin marketplace add` and `claude plugin install` there, after the
setup. Nothing is downloaded. Inside the VM the plugin is
`<name>@omni-sbx-plugins`, and its commands keep their names (for example
`/claude-security:claude-security`).

A plugin that isn't installed on the host, is installed outside
`~/.claude/plugins/`, or holds a symlink is refused, by name, when the image is
named. Each plugin's version and files are part of the image's fingerprint, so
updating a plugin on the host builds a new image, which the next run uses.
Claude Code's `.in_use` markers are left out, so a running session doesn't
change the image.

**What goes where.** `image.setup` is everything that doesn't depend on the
branch: system packages, compilers, and tools like coverage and audit commands.
`verify.setup` keeps only what does depend on it, if anything. `setup:` stays
prose for the agents: tell them the toolchain is already installed. Agents and
the gate run as root, so what the image installs under `/root` is on their
path.

**Pin every version.** The image is built once and reused, so `latest` means
whichever release was current on the day it was built. Pinned versions make
the image the same on every machine, and make a version change a recipe change.

**How a build happens.** The image is named
`localhost/omni-sbx-<pipeline>:<fingerprint>`, where the fingerprint is a hash of
`from` and `setup`. If sbx already has a template by that name, it is used. If
not, it's built: a sandbox is created from `from` with nothing mounted, given the
per-VM network allowlist, runs `setup` under `set -e`, and is then stopped and
saved as the template. The sandbox is removed whether or not the build succeeds,
once its create has made it: a create that fails or times out removes nothing,
since a name in use may be another's (remove a partial one with `sbx rm`).

**Who builds it, and who waits.** The runner builds a missing image before the
run's first turn. A runner that finds a build already in progress (another run
of the same pipeline) waits for it rather than starting a second one. One build
at a time is enforced by `.sbx-omnigent-image.lock` in `sbx.worktree_root`; the
sbx service builds one image of a name at a time instead, and never holds back
a build of another. A failed build stops the run with the end of the setup's output. Stopping the
runner during a build abandons it, and the next run builds again; remove the
leftover `image-build-*` sandbox with `sbx rm`. Changing `from` or `setup` names
a new image, so the next run builds again. `cpus`, `memory` and `timeout` affect
only the build, so changing them doesn't.

The first build costs the setup's own time plus saving the template: a spike
saved a 3 GB sandbox in about 2½ minutes. Nothing about the image depends on
the branch, so a campaign builds it at most once.

**Each run's VMs boot its own image.** Once the image exists, the runner records
it in the run's folder as `image.json`, beside `state.json`, each time it starts
or resumes the run. The launcher reads it for every session whose worktree is
one of that run's nodes and boots that image (with `--pull never`, since the
template exists only on this machine). VMs mount only their own node, so none
can reach the record. The launcher accepts only a local pipeline image
(`localhost/omni-sbx-<name>:<fingerprint>`): a record naming anything else, a
link, or a record it cannot read fails the launch before any VM is created. A
session with no record (a coordinator swarm) or a record of no image boots
`sandbox.sbx.image`. Runs of different pipelines therefore boot their own
images on one server.

`from` must carry the Omnigent host your server expects, so it should be the
image `sandbox.sbx.image` names. The server prints a note at start-up when they
differ.

**Disk.** Templates live in sbx's local image store, and each recipe change
adds one. List them with `sbx template ls`. Remove an old one with
`sbx template rm <name>` once no run uses it.

## Background work

**An agent may run long commands in the background, and the runner waits for
them.** Claude Code is built to start a long command (a toolchain install, a
build, a test run) in the background, or watch one with its Monitor tool, then
end its turn and be woken when it finishes. Ending the turn there used to look
like an unfinished reply: the agent was asked to finish, ended its turn again,
and was stopped. Forbidding background work instead would serialise every
install, build and test run.

When a turn ends, the runner reads the session's own record:

- **It returns at once** when the reply is already finished (a check's
  `CHECK COMPLETE`, a writer's `WORK COMPLETE`, a reviewer's verdict, or a
  `DISPUTED:` claim), or when the turn started nothing in the background. A
  server an agent leaves running never holds up a finished reply.
- **Otherwise it waits for the agent to be woken.** A launch is recorded as
  `Command running in background with ID: <id>` or `Monitor started (task <id>,
  ...)`, and its end as a task notification naming that id. When the
  notification arrives, the agent takes another turn and replies. The runner
  waits for that turn to settle, adds its reply to the first, and checks again.
  It prints `[background] <node>: ... waiting for it to be woken` when it starts
  waiting.
- **The wait shares the turn's own timeout.** If the turn's time runs out, or
  the session fails, the reply is handled as it stands: an unfinished one is
  asked once to finish, as before.
- **Ctrl-C stops the wait at once.** The session counts as mid-turn, so its
  record is kept.

The launch and end text is Claude Code's own, not a published interface. If a
version changes it, nothing reads as a launch and the runner stops waiting,
which is the behaviour it had before. Codex doesn't run commands in the
background, so its turns are unaffected.

**A [pipeline image](#a-prebuilt-toolchain-image) removes the longest wait.**
Most background work in a fresh VM is the toolchain install, which an image
does once per recipe instead of in every VM.

## Where builds happen

**Every stage builds on its sandbox's own disk, never through the host mount.**

- **Writers** edit and commit in their worktree, which is mounted from the
  host, and are told to build outside it (for Cargo,
  `CARGO_TARGET_DIR=$HOME/build-target`).
- **Reviewers** mount the tree read-only and put build output on the VM's disk
  (for Cargo, `/tmp/review-target`).
- **The verify gate** copies the branch onto its sandbox's disk and builds there
  from clean (see
  [Verification](#verification--the-one-check-the-orchestrator-makes-itself)).

The mount is the wrong place to build. Live, on a Rust workspace, `cargo clippy
--workspace --all-targets` took over 50 minutes through the mount and about
one on a sandbox's own disk. Builds there also read back zero-length or
truncated objects ("memory map must have a non-zero length", "section table
goes past the end of file"). A reviewer whose build couldn't run blocked, as
it must, and the writer was sent to fix code that had nothing wrong with it.

**Each sandbox's disk is a fixed 20 GB.** sbx gives every sandbox 20 GB that
can't be resized, and the toolchain shares it with every build: a Rust
toolchain is about 4 GB. Writers are told so, and told to leave coverage to the
gate, because a local coverage build costs gigabytes for a number the gate
recomputes. Live, one coder's VM-local build directory reached 13 GB, 5 GB of
it coverage output, and filled its disk mid-module. A [pipeline
image](#a-prebuilt-toolchain-image) saves the install time but not the disk:
the toolchain still lives on the same 20 GB.

**`build_cache:` is retired.** It carried build output from node to node
through the mount, and with every stage building on its own disk nothing used
it. A pipeline that still sets it is refused when it loads: delete the line.
`--no-build-cache` is gone too. A cache left by an earlier version is under
`<canonical-root>/_buildcache/` and can be deleted.

## Verification — the one check the orchestrator makes itself

Every gate downstream of a writer is an **agent's word**: a reviewer's
`VERDICT:` line, a coder's "the tests pass". Nothing in the DAG executes the
suite, so a writer that does nothing and reports success can sail through.
Observed live: an implementer left both crate roots holding the test author's
*"intentionally empty"* placeholders, changed only `Cargo.lock`, reported
success — and collected `VERDICT: APPROVED` from **two independent reviewers**.
Only the judge caught it, by diffing.

Four things close that gap.

**A writer has to say it finished (automatic).** Every writer turn, the first
and every re-drive, must end its reply with a line reading exactly
`WORK COMPLETE`, and nothing is committed until it does. Seen live: a test
writer twice ended its turn saying it was waiting for a background compile, and
both times the runner committed what was there, temporary stubs in production
code included. A writer that ends its turn on background work it started is
waited for (see [Background work](#background-work)). An unfinished writer
with nothing left running is asked once to finish before anything is
committed. If its
answer still doesn't say it finished, the runner keeps its turn record, commits
the tree as partial work, and stops the run, rather than send a tree that may be
mid-change to review. `--resume` runs the stage again from that commit. A reply
raising `DISPUTED:` needs no finish line, because the dispute stops the run
either way.

**The no-op guard (automatic).** After a writer commits, the runner compares its
branch to the tree it was cut from and requires at least one changed file that
is not build output. A no-op is re-driven with the specific evidence ("the only
files you changed were … `Cargo.lock`"), up to the review round cap, then fails
the stage rather than handing an empty branch to reviewers. Tune what counts as
build output with **`generated:`** (glob patterns, matched against the full path
and the basename; default covers `*.lock`, `*.sum`, `package-lock.json`,
`npm-shrinkwrap.json`, `pnpm-lock.yaml`).

**Guarded checks (opt-in).** A blocking finding closed by editing the thing that
produced it leaves every gate green and no trace. Live, a writer closed a
blocking supply-chain finding by appending three advisory ids to the auditor's
ignore list and deleting the comment block documenting the one pre-existing
acceptance; both reviewers then approved the branch without mentioning either,
and it shipped. Declare the files that *are* a check with **`guarded:`** and the
runner diffs the branch under review and names every one it touched, as a
required review item:

```yaml
guarded:                       # optional — files that ARE a check
  - .cargo/audit.toml          # suppression lists
  - deny.toml
  - .github/workflows/*        # CI definitions
  - scripts/verify.sh          # the gate itself
```

This never *forbids* the edit — a module whose job is adding CI must edit CI. It
only makes passing over one in silence impossible: the reviewer is told to diff
each file and state explicitly whether it is a genuine fix or a way to stop a
check reporting, and that approving one without mentioning it is itself a review
failure. There is **no default set**, deliberately: which files constitute a
check is a property of the project, and shipping a list naming `deny.toml` would
teach the launcher one ecosystem's tooling. Writers are told the matching rule
directly too — no test, gate config, linter config, CI workflow, or
ignore/allow-list entry may be weakened to close a finding, and any legitimate
change to one must be disclosed in the reply.

**Guard the pipeline's own contract, not only the repo's checks.** Everything
above is a gate's *configuration*; `pipeline.yaml` is the gate's *terms*. When
it lives inside the repo it builds — a common layout, since a pipeline wants
versioning alongside the code it drives — a module that finds a stage contract
inconvenient can edit the acceptance criterion instead of meeting it, and
nothing downstream will mention it. That is the supply-chain move one level up:
same silence, larger blast radius, because the contract binds every later
module too. List the directory:

```yaml
guarded:
  - omnigent/*                 # the pipeline yaml and its prompt files
```

A pipeline defined outside the repo it builds loses nothing by listing it: the
runner only diffs the branch under review, so a path that never appears there
costs nothing.

This is deliberately **pure git inspection in the trusted plane**. The obvious
alternative — having the runner run `cargo test` in the node's worktree — would
execute agent-authored code on the host with the publish token in the
environment. That is a sandbox escape, so the guard checks only what it can
observe without running anything.

**Reviewers must verify (prompt-enforced).** The shipped `security-reviewer` and
`bug-reviewer` templates, and the runner's own review turn, now forbid returning
`VERDICT: APPROVED` on a change the reviewer did not execute. Missing tooling is
a reason to install it or to block — never to approve on inspection — and a stub
or leftover placeholder is a blocking finding in its own right.

**A silent reviewer gets asked, not assumed.** Making reviewers do real work has
a cost: installing Postgres and running an instrumented coverage build outlives
the turn, so the reviewer's last message is mid-narration ("Running code coverage
check with `cargo-llvm-cov`. I will wait for it to complete.") and carries no
`VERDICT:`. A missing verdict counts as BLOCKING — the safe default — but paying
that on silence alone is expensive and usually wrong: it re-drives a coder, runs
the whole review again, and hands the coder narration in place of findings. So
when the settle-poll window expires the runner spends **one turn asking for the
verdict**, and only a reviewer that still will not answer is treated as blocking.
When it does answer, the loop-back carries *both* the earlier narration (where
the findings actually are) and the verdict reply.

The nudge is **pasted inline**, not staged as a task file. An agy turn is
normally written to `OMNI_TASK.md` with only a pointer pasted, because agy drops
multi-line pastes — right for a task, wrong for this. A reviewer that believes it
is mid-work does not stop to re-read a file: three consecutive rounds of an agy
reviewer recorded no verdict at all, and not one of their transcripts contained
the nudge text. It is still flattened to a single line, because the paste
constraint is real; only the file indirection is skipped.

**A reviewer still producing output is not silent.** Reviewers must EXECUTE
what they review, so a review legitimately runs for tens of minutes. Timing that
against a wall clock punished the reviewers doing the most work: one agy reviewer
recorded **no verdict in three consecutive rounds** while its reports read
*"Running `cargo test -p discover-k8s -j 2` in the background … I will wait for
it to complete."* Each expiry cost a full extra round plus a re-driven coder.

The verdict wait is therefore a **silence** deadline, not a total budget: it
restarts whenever the reviewer emits anything. That is measured as a *delta* —
the id of the newest item, compared across polls — because neither status nor
item type can tell a reviewer mid-build from one that stopped. An absolute
ceiling still bounds a reviewer that narrates forever without ever voting.

**A reviewer that never voted did not vote AGAINST the branch.** It failed to
review, and that is a different failure with a different remedy. Conflating them
re-drove the coder over a branch nobody had objected to and handed it the
reviewer's own narration as findings — a coder replied, correctly, *"there is no
actionable finding to address — it names no defect, file, line, or assertion."*

So silence now re-runs the **review**, not the writer. If it still does not
conclude after the retries, the run **blocks**: silence remains BLOCKING, the
safe default, but it never re-drives a writer, because there is nothing to hand
one. Only an explicit `VERDICT: BLOCKING` produces findings, and a silent
reviewer standing beside a real blocker contributes nothing to them.

**A reviewer that has voted is freed immediately — the moment IT votes, not
when the round decides.** Review rounds create fresh sessions each time, so a
blocked two-reviewer gate holding its VMs to the end of the chunk peaks at
`reviewers x rounds` microVMs on one branch.

Freeing them per ROUND was still not enough. Reviewers run one at a time, and
are required to *execute* what they review — so a reviewer that has already
voted sits on a full guest the reviewer still building needs. Observed live: a
reviewer voted `APPROVED` and its idle 6 GB guest stayed up for **1h50m** while
the remaining reviewer's build thrashed at load 18 with every linker at 0% CPU,
on a host holding three guests in 17 GB. Each reviewer's VM now goes back as
soon as its own verdict is recorded; the end-of-round disposal stays as the
backstop for a delete that failed. `--keep` still keeps everything.

**Every agent except the planner is told it runs unattended.** A coder hit a
genuine requirements conflict, resolved it correctly, verified the suite green —
and then opened a modal asking permission for the change it had *already made*.
Nothing surfaced that question to the console, and the reviewer could not see it
either: it blocked five consecutive rounds on the change being "un-escalated"
while the escalation sat in a modal neither of them could reach.

The instruction is therefore not merely *don't ask* but **your reply is the only
channel that reaches anyone** — a human, a reviewer, or the record. Resolve
conflicts using the frozen tests and the invariants as tie-breakers, state the
decision and the reasoning in the reply, or label it `DISPUTED` and stop.

The **planner is deliberately excluded**: its interactive approval gate is the
design, and it is the one stage with a human genuinely attending.

**A dispute stops the run.** A dispute is a line that *starts* with `DISPUTED:`
followed by the claim; the word anywhere else is the instruction echoed back.
Which stages it stops depends on the kind:
- **A writer:** the run stops after its work is committed.
- **A contract check, or a reader other than the planner:** the run stops before
  any later stage runs, so the writers never build on a contract it disputes.
  The stage isn't recorded as complete, so `--resume` runs it again once the
  contract is settled.
- **A reviewer:** only when it also blocks. A dispute beside an approval is an
  observation.

Re-driving a writer can't fix a contract it isn't allowed to change, so carrying
on would only spend the run's rounds. The disputing stage's full reply is saved
under `turns/`. A dispute in the wrong shape, such as the marker in a heading,
can't be read, so the run continues and prints a `[dispute]` warning instead.

Belt and braces, a turn that opens a prompt anyway is **answered** rather than
left to wait out the turn budget. The runner reads the session's pending
elicitations, which it checks *before* status, because a session reads `running`
for as long as its modal is open:

- **A permission prompt is accepted.** The microVM is the containment boundary,
  so a prompt inside one is latency, not a safety decision.
- **A question picker is declined, with a note.** Claude's AskUserQuestion
  arrives as a permission prompt for that tool. A bare yes carries no answers,
  so Claude opens its own picker in the VM's terminal, where nobody can see it,
  and the turn hangs. The note tells the agent to ask in a normal message
  instead, which you answer in the session.

Each answer prints an `[elicit]` line. With `--no-auto-approve` the turn fails
fast instead, and the error carries the question, so it appears on the console
instead of only in the web UI.

A picker would not prove a human answered anyway: anyone with edit access to a
session can answer its prompts. What only a human decides is the plan, through
its approval (see [Approval on GitHub](#approval-on-github)).

**A writer may not close a finding by deleting the check.** A blocking finding
reaches a writer as a mandate, and that is dangerous when the finding is wrong.
Observed live: a reviewer told a coder to drop `GetGroup` from its permissions
manifest, but the module's frozen test asserts that set *exactly* — "no more, no
less" — so obeying meant deleting the assertion, which the coder duly did. The
next reviewer caught it and named the correct disposition: *escalation as a
test/contract dispute, not editing the manifest and the frozen test.* Every
loop-back now says the suite is frozen, that a finding satisfiable only by
changing a frozen test is either wrong or a contract dispute, and that reporting
it as **disputed** is a correct outcome. Silently removing an assertion is worse
than leaving a finding open — the check that would have caught the next
regression goes with it.

**A writer's branch is reconciled with its worktree before anyone reads it.** A
native-terminal writer keeps working after its turn reports done *and* after the
settle-and-commit fires: one committed a 31-line manifest at 23:58 and wrote the
1080-line implementation at 00:26, leaving its branch a stub. No grace at commit
time covers a 28-minute gap, so the reconcile happens where the divergence
starts to matter — immediately before a review stage creates its reviewers.
That placement is the point: reviewers mount the **worktree** `:ro` while the
judge clones the **branch**, so a divergence means they disagree about what a
candidate even is, and one spends half an hour on code the other never sees.
Late work is settled and committed as `<node>: late write`; a clean worktree
costs nothing, and a reconcile that fails never fails the review.

**A write cut off half-way never reaches a branch.** Many tools save a file by
writing `<name>.tmp.<pid>.<...>` and renaming it into place. Cut off between the
two, by a VM stopped mid-write or a host power cycle, the temporary file stays
behind, and a resume once committed it into a writer's branch while the change
it carried never reached the file it was for. Every clone an agent writes in
hides that shape (a digit after `.tmp.`, at any depth) in its local exclude
list, which is never committed, so no commit takes it and it never looks like
new work. Each commit of a node's work names what it held back, and the file
that may lack the change: `[commit] <node>: left out <leftover>: a write that
never finished; <file> may lack that change.` The leftover stays in the worktree,
and a tracked file of that shape is committed as usual.

**A finished VM is freed, not held to publish.** A reader, a judge, and any
writer nothing can loop back to are done the moment their stage completes —
every turn on one happens inside its own stage, and only two things re-drive a
writer: a review stage naming it in `on_block`, and the verification gate
looping back to the writer that produced the published branch. Holding the rest
until the chunk published cost a full guest each through the refactor, the final
review and the gate: the heaviest stretch of a module and exactly when the
memory is wanted. Observed live on a 17 GB host, a finished judge held 6 GB
while a refactor's linker was being OOM-killed.

The rule is deliberately conservative where the DAG cannot answer it: a pipeline
that publishes "the last writer", or a judge's pick, could loop back to a writer
that cannot be named statically, so in those shapes no writer is released.
`--keep` still keeps everything, and the disk preflight uses the same rule, so
the estimate and the behavior cannot drift apart.

**A writer kept for a loop-back is freed when room runs short.** While it waits,
it holds a whole VM's room on the host's VM budget. When any VM of the run has
waited ten minutes for room, the run frees the writers it keeps idle, and again
after each further ten minutes. Without that, two runs that each hold idle
writers can wait for each other's room forever. A writer being driven is never
freed. Work it wrote after its turn is committed first, and a loop-back to it
boots a new session on the same worktree, as after a `--resume`: its branch and
files are intact, but the new session starts without the old conversation.
`--keep` frees nothing, so a `--keep` run can still wait on another run.

**Every report is written down first.** Disposing a session *deletes* it, so a
reviewer does not outlive its own vote — and an `APPROVED` verdict used to be
reduced to a single token with the report dropped on the spot, which is the
reasoning behind a decision to ship. Each report is now captured before the VM
goes, and kept in two places:

- **`<run>/reviews/<stage>-<reviewer>-r<n>.md`**, written as each round decides.
  The run directory survives a failed run, so a blocked run keeps the reports
  that explain *why* it blocked. Also carried in `state.json`, so `--resume`
  still publishes the rounds that ran before the crash.
- **`docs/plans/<pipeline>[-<module>]-reviews.md`**, committed onto the branch
  being published and linked from the pull request, which also carries the
  roster — so a reader sees that round 1 blocked without opening anything.

Records use the messages-only transcript reader: no tool calls and no tool
output, because a tool result can carry file contents or environment from inside
the VM and this is committed to a repository.

Nothing is written to a candidate's branch mid-review — a competition is still
live at that point — so the buffer is committed once, to the winner, at publish.

**Writers' turns are captured too, when they are about to be lost.** A session
is DELETED when its microVM is disposed, and teardown disposes everything
moments after a run ends — so a turn that failed or never returned leaves
nothing behind but its own timeout line. Twice that cost an hour with no way to
learn why. The runner now writes `<run>/turns/<node>.md` at the moments the
record is about to vanish:

- a turn that **failed** or **never returned**, captured before the exception
  propagates into teardown;
- a turn, or an interactive **planning session**, interrupted with **Ctrl-C** —
  the plan reaches the run state only when its stage *completes*, so
  interrupting an approval that a human has spent half an hour on used to
  destroy every question, answer and draft along with the session; and
- every **loop-back fix turn**, pass or fail, since that session is disposed at
  publish and what a writer did with a reviewer's findings is exactly what
  someone reading the pull request later wants to see.

Repeated re-drives get `-2`, `-3` suffixes rather than overwriting. These are
diagnostics and stay in the run directory — unlike reviewer reports, they are
not committed to the branch. Every step is best-effort: a diagnostic that can
fail a run is worse than no diagnostic.

**`setup:` tells them how.** A fresh microVM has no project toolchain, and an
agent that cannot build is exactly where verification quietly turns into
guessing. `setup:` (or `setup_file:`) states how to prepare the VM, and is
relayed into every builder and reviewer turn along with the fact that egress for
it is already allowed:

```yaml
setup: |
  This VM has no Rust toolchain preinstalled. Install one before you begin:
    curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y
    . "$HOME/.cargo/env"
  Then `cargo test` must run for real before you report any result.
```

With a pipeline [`image:`](#a-prebuilt-toolchain-image), the toolchain is
already installed, so say that instead and keep only the project's own steps.

**Size the gate's sandbox, because nothing else will.** The gate builds its own
box rather than going through the server, so `sandbox.sbx.cpus` and
`sandbox.sbx.memory` — which cap every *agent* VM — never reach it. Left unset,
sbx gives a guest **every host CPU** while capping its memory at **half the
host**, and most build tools set their job count from the CPU count: that many
compilers and linkers at once, inside a guest with half the machine's memory.

The failure is silent and lands in the wrong place. Observed live: the gate's
linker was killed while the *same branch* built and tested cleanly in a capped
agent VM — and the runner has no way to tell that from a failing suite, so it
blamed the branch and re-drove a writer, which duly started editing the
project's build config to work around a limit that was never the code's fault.
Set `verify.cpus` and `verify.memory` to whatever the agent VMs get.

**Pin the gate's image too.** `sandbox.sbx.image` doesn't reach the gate either: it
boots the launcher's default, `ghcr.io/omnigent-ai/omnigent-host:latest`, unless
`verify.image` names another. Set it to the image your agents run, or the branch is
verified on a different toolchain from the one it was built and reviewed on. With
a pipeline [`image:`](#a-prebuilt-toolchain-image), the gate boots that image and
`verify.image` is refused.

**The gate gets the operator's allowlist.** Its network access is the server's
`sandbox.sbx.egress_allow`, resolved the same way as for agent VMs (unset is the
default list, `[]` is lockdown), plus anything sbx's own global rules allow. The
runner can't read the server's config, so the server publishes the resolved list
at startup to `.sbx-omnigent-egress.json` at the top of `sbx.worktree_root`. A
pipeline with `verify:` refuses to start, before any VM, if that file is missing:
restart the server, and check `--worktree-root` is the same directory.

**`setup:` is PROSE, and `verify.setup:` is SHELL.** They look like they should
be the same field and they are not. `setup:` is addressed to an agent — it can
explain, insist, and say what is not acceptable, and it is relayed into turns as
text. The gate has no agent to read it: it runs one `sh -c` program.

This was learned the hard way. `setup:` used to be pasted into the gate's
script, which produced:

```
sh: 2: This: not found
```

— exit **127** on the first word of a sentence, before the project's command was
ever reached. That looked exactly like a failing test suite, so the runner
re-drove the writer to "fix" it, re-ran the whole review gate, and repeated
three times before failing the run. Nothing was wrong with the code.

Two things now prevent a repeat:

- **A pipeline with a `setup:` block and a `verify:` gate must set
  `verify.setup`** — loading it fails otherwise, before a single VM is
  provisioned. Set `verify.setup: ""` to state explicitly that `verify.command`
  installs what it needs itself (a committed repo script, say).
- **One giant line cannot eat the evidence.** Output handed back to a writer is
  capped, keeping the *tail* — right for a test suite, whose summary is at the
  end, and wrong the moment a single line is enormous. A build tool that fails
  to link prints the whole failing compiler invocation as one line of ten
  thousand characters, so the cap kept that and dropped the diagnostic
  explaining it: measured at 10,382 characters of evidence containing not one
  `file:line` pointer. Over-long lines are now shortened individually, first,
  so the budget goes to text a reader can act on.
- **A prologue that dies is infrastructure, not a verdict.** The gate echoes a
  marker between the prologue and the command; if the marker never appears, the
  command never ran, and that fails the RUN rather than looping a writer over a
  broken setup script it cannot fix.

**`verify:` is the gate that actually runs the tests.** Everything above makes
dishonesty detectable; this makes correctness *provable*. Before a branch
publishes, the runner stands up a **fresh, disposable microVM** on a clean clone
of exactly that branch, runs `verify.setup` followed by `verify.command`, and
believes only the exit status. Both run in a copy of the branch on the sandbox's
own disk, so nothing is built through the mount: a build that writes through
the mount to the host was several times slower live. A runner given
`--sbx-service` has the [sbx service](CLOUD.md#the-sbx-service) make the gate's
VM: the runner sends the clean clone as a tar, and the VM mounts nothing of the
host's.

```yaml
verify:
  coverage_min: 95
  timeout: 2400            # seconds; overrunning fails the gate
  cpus: 4                  # the gate's OWN sandbox — see below
  memory: '8g'             # the host's VM budget charges it
  setup: |                 # SHELL: the gate's VM has no toolchain either
    curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y
    . "$HOME/.cargo/env"
  command: |
    cargo test --workspace --locked
    cargo llvm-cov --workspace --locked --fail-under-lines {coverage_min}
```

`{coverage_min}` is substituted (by literal replace, not `str.format` — a real
shell command is full of braces), so the threshold lives in one place. The tool
enforces its own threshold and the runner reads only the exit code: no number is
ever parsed out of agent output, and no agent is asked to report one.

**Any language.** The command is yours; the launcher never learns what a test or
a coverage report is. Starting points — check the exact flags against your own
toolchain, these are not verified here:

| Ecosystem | `verify.command` |
| --- | --- |
| Rust | `cargo test --workspace --locked`<br>`cargo llvm-cov --workspace --locked --fail-under-lines {coverage_min}` |
| Python | `pytest --cov=<pkg> --cov-fail-under={coverage_min}` |
| Go | `go test -coverprofile=c.out ./...`<br>`go tool cover -func=c.out \| awk '/^total:/ {gsub(/%/,"",$3); if ($3+0 < {coverage_min}) exit 1}'` |
| Node (jest) | `jest --coverage --coverageThreshold='{"global":{"lines":{coverage_min}}}'` |
| Node (vitest) | `vitest run --coverage.thresholds.lines={coverage_min}` |
| .NET | `dotnet test /p:CollectCoverage=true /p:Threshold={coverage_min}` |
| Java | configure the JaCoCo `check` rule in your `pom.xml`, then just `mvn -q verify` |

Two things those illustrate. **Go has no threshold flag** — you compare the number
yourself and `exit 1`, which is fine because the gate only reads the exit status.
And the Go and jest commands are full of braces (`awk '{...}'`, JSON) that a
`str.format` substitution would corrupt or raise on; the literal replace exists
for exactly them.

**`coverage_min` is optional.** Omit it and the gate is purely "the tests really
pass" — still the single most valuable thing here, and it needs no coverage
tooling at all:

```yaml
verify:
  command: make check
```

**Who repairs a failing gate — and why `acceptance:` must not contradict it.**
A gate failure is closed by the writer that PRODUCED the branch, which after a
judge is the refactor node: it is the only writer running once an
implementation exists, so tests added there cannot invalidate a competition
that already happened. Then every stage after it that checks its branch runs
again on the changed branch, in pipeline order, before the gate re-runs. Write
an `acceptance:` that forbids that repair — *"the
test suite is frozen after the tests stage"* — and any module below
`coverage_min` becomes unpublishable: the gate fails, the runner routes the fix
to the refactor node, and that fix is the thing the reviewers were told to
refuse. Live, this halted a module at review-r with both readings defensible
and neither actionable. If your contract freezes tests, say which half is
which — weakening an existing test (changing, deleting, relaxing, skipping) is
a frozen-artifact change; adding coverage the gate demands is not.

**What runs again after a gate fix.** Every review, `scans:` and `verifies:`
stage that depends on the fixing writer, through `needs` or `from`, runs again
in the order the pipeline lists them. In a refactor → bug review → scan →
triage pipeline that's all three, so a gate fix is bug-reviewed, scanned and
triaged like the refactor's first version, and the scan records a new round.
If one of them blocks, it sends the fix back as it would have the first time,
within its own round cap. Writers, judges and readers don't run again: they
produce work rather than check it, and re-running a judge could change which
branch ships. Neither do stages that check a different branch, such as the
other candidate's review in a race.

**The gate user.** By default every gate step runs as the image's default
user, root. `verify.user` names an ordinary user instead, and every step runs
as that user (`sbx exec -u`), `verify.setup` and `demo` included:

```yaml
verify:
  user: gate               # image.setup creates it, with a home directory
  command: make check
```

Set it whenever your image can provide such a user:

- **Least privilege.** The gate runs code an agent has just written, and an
  ordinary user is all it needs.
- **Root tests something else.** Root skips file-permission checks, and code
  takes root-only branches under it. CI and production don't run as root. For
  example, a Postgres test fixture that sees root starts the cluster as
  `postgres`, which can't read the branch's copy under `/root`.

The rules:

- **The image must create the user, with a home directory.** Each step copies
  the branch to `$HOME/omni-verify`, so that copy must be the user's own.
- **Anything the steps need must work for that user**: tools installed under
  `/root` don't.
- **A plain username only**: lowercase letters, digits, `_` and `-`, starting
  with a letter or `_`, up to 32 characters. A uid, a `user:group` pair, `root`
  and `0` are refused when the pipeline loads.
- **`verify:` refuses keys it doesn't know**, so a misspelt `user` stops the
  run at load rather than running the gate as root.
- **A step that can't run as the user is the gate's own failure, not the
  branch's.** Examples: a user the image lacks, or a branch copy the user
  can't read. It stops before the setup marker, so the run stops, and no
  writer is sent back to fix it.

### Declared egress

**List the hosts your setup and gate fetch, and the runner checks them first.**
Without this, a host the VMs can't reach is found mid-campaign: a reviewer that
can't install a toolchain, or a gate that can't run after every review passed.
List each host under `egress:`, as `host` or `host:port` (port 443 when left
off). A host is something the pipeline fetches from, not an allow rule, so
patterns, URLs and IPv6 are refused when the file loads.

Before the first turn, the runner creates a short-lived sandbox with nothing
mounted. It gives that sandbox the same per-VM list the gate gets, asks sbx
(`sbx policy check network`) about each declared host, then removes it. sbx
decides with its global rules and the per-VM list together, as it does for a
real VM. Agent VMs get that list plus their own dial-back and harness hosts, so
a host that passes is reachable from every VM in the run.

A denied host refuses the run, naming the host and sbx's reason. Add it to
`sandbox.sbx.egress_allow` in the server config and restart the server, or drop
it from `egress:`. A non-empty `egress_allow` replaces the default, so keep the
default entries you still need. `egress:` never grants anything itself: the
operator's list stays the ceiling. A pipeline without `egress:` gets no check
and no extra VM.

The check covers sbx's policy, the layer every past failure was in. It can't
see a host firewall or an outage between the host and the internet.

### When the sandbox stops a reviewer's check

**A check the sandbox stopped is reported once, not filed as a finding.** A
reviewer that can't run a *supplementary* check because of the sandbox (an
audit whose advisory database sits behind a refused host, a scanner whose
download is blocked) lists it in a block headed `ENVIRONMENT-LIMITS:`, one `- `
item per check. Without it, every reviewer filed the same sentence against the
code every round.

The runner prints each check once per review stage, the first round it appears,
and the pull request lists them under "Checks the sandbox could not run", with
who raised each one. They are never filed as issues or added to the findings
ledger. If a check needs a refused host, add the host to
`sandbox.sbx.egress_allow` and declare it under `egress:`.

The block is never for the build or the test suite. A check listed there wasn't
run, so no approval rests on it.

**When the environment stops the build or the tests, the reviewer can't
verify, and says so with `VERDICT: UNVERIFIED`.** That's for a toolchain it
couldn't install, a dependency failing to build before any of the branch's own
code compiles, or a host the sandbox refuses, with no defect found in the code.
A compile error in the branch's own code is a defect, and still
`VERDICT: BLOCKING`.

These used to be `BLOCKING`, and every block re-drives the writer. Live,
reviewers blocked because cargo was unavailable or a cached dependency object
was empty. The coder, handed that, found nothing to fix and changed a deferred
item instead, and the next round found a defect in that change.

`UNVERIFIED` is handled like a reviewer that states no verdict. It never
approves:
- **If nobody blocked,** the reviewers run again on fresh VMs, and the writer
  isn't driven.
- **If a review still can't verify after the retries,** the run stops, and the
  console prints what stopped each reviewer. Fix the environment (toolchain,
  image, egress), then `--resume`.
- **Beside a `BLOCKING` reviewer,** only the blocker's report goes to the
  writer.

### Polyglot repos: delegate to the repo

For a repo spanning several languages, do NOT inline the detection logic in
`pipeline.yaml`. Call a script the repo owns:

```yaml
verify:
  coverage_min: 95
  command: ./scripts/verify.sh {coverage_min}
```

The polyglot logic then lives with the code that changes, you and CI run the
byte-identical gate locally, and — because the script is in the agents'
worktree — a writer told to close a coverage gap can READ the bar it is held to
instead of guessing. A campaign whose modules use different languages needs no
config change either: the script branches on what is actually present.

```sh
#!/bin/sh
# scripts/verify.sh — the gate. Usage: ./scripts/verify.sh [min-coverage]
set -eu
MIN="${1:-95}"
ran=0

if [ -f Cargo.toml ]; then
    ran=1
    cargo test --workspace --locked
    cargo llvm-cov --workspace --locked --fail-under-lines "$MIN"
fi

if [ -f pyproject.toml ]; then
    ran=1
    pytest --cov --cov-fail-under="$MIN"
fi

if [ -f package.json ]; then
    ran=1
    npm ci
    npx vitest run --coverage.thresholds.lines="$MIN"
fi

# A detection-based gate that detects nothing must FAIL, not pass.
[ "$ran" = 1 ] || { echo 'verify: no toolchain detected' >&2; exit 1; }
```

Two traps that shape it. A script that detects nothing must **fail** — otherwise
a branch publishes having run zero tests, which is the exact failure the gate
exists to prevent, reintroduced one level down. And `[ -f x ] && cmd` aborts the
whole script under `set -e` when `x` is absent (the `&&` list returns non-zero),
so use `if`/`fi`.

*Where* it runs is the design. On the host it would execute agent-authored code
in the trusted plane beside the publish token. In an agent's own VM it would
trust an environment that agent had write access to for an hour — a shimmed
`cargo` on `PATH` defeats the check. So it gets its own sandbox, created from the
committed branch (not the writer's worktree, which also keeps gigabytes of build
output out of it), given **no credentials of any kind**, and destroyed in a
`finally` even on timeout.

**A failure loops back to the writer that produced the branch** — the refactor
node, typically. That is the only writer running after an implementation exists,
so adding tests there cannot invalidate a competition that already happened. It
is told to ADD tests and explicitly forbidden from modifying an existing test or
hollowing out production code to move the number; its review gate then votes
again on the changed branch before the gate re-runs. Bounded by the review round
cap, after which the run stops **without publishing**.

A sandbox that will not start is treated as infrastructure, never as a verdict —
it says nothing about the branch, so it fails the run rather than looping a
writer back over something they cannot fix.

### The pull request as evidence

A passing suite shows the code satisfies its tests. It does not show a reviewer
the thing *running*. **`verify.demo`** is a second command, run in the **same
sandbox** right after the gate passes — same clean checkout, so what it exercises
is exactly what was just tested — and its captured output becomes the pull
request's proof:

```yaml
verify:
  command: ./scripts/verify.sh {coverage_min}
  demo: ./scripts/demo.sh
```

A demonstration is expected to be **hermetic**: it stands up whatever it needs
*inside* the sandbox — a database, a TLS server, fixtures — so it proves real
sockets, a real handshake, and real queries without reaching a live endpoint or
holding a credential, and reproduces identically for whoever reads the PR. A
non-zero exit fails the gate, because publishing "proof it works" beside a
failing demonstration is worse than not publishing.

The PR body is then assembled from what actually ran:

- **What shipped** — the module and its scope.
- **What this pull request must say** — when the approved plan has a section
  headed `Pull request text` (a section number before it is fine), that section,
  copied word for word. A module whose heading names it in brackets, such as
  `` ### `[m1]` ``, gets only its own subsection. It is capped at 8,000
  characters, with a pointer to the plan. The planner is asked for the section,
  with the statements themselves rather than the brief's rule, whenever the brief
  says what the pull request must state.
- **How it was designed** — links to `docs/plans/<name>-<module>.md` and the
  session record beside it.
- **How it was proven** — the gate's command, its exit status, and its captured
  output (folded into a `<details>` block; coverage tables live here, if your
  command emits one).
- **Proof it works** — the demonstration's command and output, shown open,
  because it is the thing the reviewer came to see.

Output is ANSI-stripped, scrubbed of secret-shaped fragments (a connection proof
prints connection strings), tail-capped per step with an explicit truncation
note, and fenced with a fence long enough to survive backticks in the payload.

**Nothing the pipeline writes to GitHub notifies anyone.** Agent text reaches PR
titles and bodies and the issues findings are filed as, and GitHub notifies whoever
is named after an `@`. A reviewer writing about the npm package `@types/node` would
notify the account `types`. So every title and body is sent with each mention in a
code span: it reads the same, and GitHub ignores mentions inside code. Code blocks,
inline code, HTML comments, email addresses and URLs are left as they are. The
plan's `Pull request text` is planner-written, so its closing keywords (`fixes
#12` and the like) go in code spans too, and merging the pull request closes
nothing it names. The summary line keeps its own.

None of this makes an agent honest — it makes dishonesty **detectable at the
stage that produced it**, instead of three gates later.

## The branch-as-artifact model

Every **writer** works in its own git worktree on its own branch, in its own
microVM — writers never share a filesystem, so two autonomous coders can run
concurrently without racing. Reviewers and judges mount a specific branch `:ro`.
Branches are the artifacts that flow along DAG edges:

- an edge (`needs`/`from`) means the downstream writer's worktree is **cut from**
  the upstream branch — e.g. a coder inherits the TDD writer's tests;
- competing writers each get an isolated branch off the same seed;
- a **judge** checks out every candidate branch side by side and picks one;
- the orchestrator (trusted host plane) does **all** git — commit each writer's
  tree to its branch, cut downstream worktrees, merge, select, publish. Agents
  never run git.

## Task-optional execution

- **With `task:`** — the runner drives every stage to completion (plan → write →
  review/loop → judge) and publishes.
- **Without `task:`** (omit `task:` and `acceptance:`) — the runner provisions
  the whole topology (each node's isolated worktree + microVM session, writers
  `rw`, readers/reviewers/judges `:ro`), drives nothing, and prints the
  role→session bindings for you to drive by hand (UI or `omni-sbx-swarm send`).

The same file thus both spins up a swarm to poke at and runs the full loop to a PR.

## Templates

Shipped role prompts you can name in `agents.<name>.template` (each written for
the isolated-branch model — the agent works on its own branch; the orchestrator
commits/merges):

| Template | Role |
| --- | --- |
| `planner` | Read-only design plan (prose, no code); asks questions (interactive) or raises `QUESTIONS:` (unattended). |
| `tdd-writer` | Writes **tests only** from the plan; never implementation. |
| `coder` | Implements to the acceptance contract; makes upstream tests pass. |
| `security-reviewer` | Read-only security audit; ends with `VERDICT:`. |
| `bug-reviewer` | Read-only correctness audit; ends with `VERDICT:`. |
| `contract-checker` | Read-only check that the frozen suite, brief and plan can all be met; for a `checks: <tests stage>` stage. |
| `plan-checker` | Read-only check of a plan's claims about existing code, each with a command and its output; for a `checks: <plan stage>` stage. |
| `judge` | Compares competing candidate branches; ends with `SELECT: <id>`. |
| `refactoring` | Behavior-preserving cleanup of working code; keeps all tests green. |

Override any of them with an inline `prompt`/`prompt_file`, and augment with
`skills:`.

## Runner flags

`python -m sbx_omnigent.runner` (or `omni-sbx-pipeline`):

| Flag | Meaning |
| --- | --- |
| `-c, --config` | Path to the `pipeline.yaml`. Pass this or `--pipeline-in-repo`. |
| `--pipeline-in-repo` | The pipeline's path inside the `--publish-repo` repository, in place of `-c`: the pipeline and the code the run builds on are read from its default branch on GitHub, at one commit (see [The pipeline and the code from GitHub](#the-pipeline-and-the-code-from-github)). With `--resume`, it is read at the commit the run started from, and `--run-id` is needed. |
| `--canonical-root` | Host dir for the canonical repo mirrors, kept bundles and disk records (required unless `--run-root` is set; `OMNI_SBX_CANONICAL_ROOT`). |
| `--worktree-root` | Must equal the server's `sbx.worktree_root` (required; `OMNI_SBX_WORKTREE_ROOT`). Runs go in its `runs/<pipeline>` folder unless `--run-root` is set. |
| `--run-root` | Only for a runner per project (see "One user or a user per project" in the README): the project's own folder (`OMNI_SBX_RUN_ROOT`). Its runs go in `<run-root>/runs/<pipeline>`, and its mirrors and records in `<run-root>/canonical`, or in `--canonical-root` when that lies inside it. The server's `sbx.run_roots` must name the same folder for the runner's account. Refused unless it belongs to the runner's user and no other user may write it; every folder above it must belong to root, the runner's user or the server's user, and must not be writable by its group or others unless sticky. |
| `--server` | Omnigent server URL (default `http://localhost:6767`; `OMNI_SERVER`). |
| `--login-home` | On a server with accounts, the `HOME` that `omnigent login` ran with for the runner's account; the runner signs in from that stored login (`OMNI_LOGIN_HOME`; see [Servers with accounts](#servers-with-accounts)). |
| `--share-with` | Omnigent username to share every session with, so the run shows in that person's web UI (`OMNI_SHARE_WITH`). Planners get edit access, to be answered; every other session is read-only. Needs `--login-home`. |
| `--run-id` | Unique run id (default: the pipeline `name`). |
| `--publish-repo` | Push target for publish (default: `repo`). |
| `--keep` | Leave the microVMs + worktrees up for inspection instead of tearing down. |
| `--no-interactive-plan` | Don't block the plan stage on human approval — use the planner's single-turn output as-is. |
| `--plan-approval` | `session` (default): you approve by typing `APPROVED` in the planner session. `digest`: only an approval record naming the plan's digest counts (see [Approval by digest](#approval-by-digest)). `github`: once the plan is final, a review on GitHub by `--plan-approver` starts the build, and the pipeline's first stage must be its planner (see [Approval on GitHub](#approval-on-github)). Refused with `--no-interactive-plan`. |
| `--plan-approver` | With `--plan-approval github`, and only then: the numeric GitHub user id whose approval starts the build. The publish token must act as another account. |
| `--no-auto-harvest` | Don't start an agy token harvester for this run; refuse instead when the swap secret is stale (use when one runs elsewhere). Through `--sbx-service` none is ever started: the service's user runs it. |
| `--skip-disk-check` | Skip the preflight that refuses to start when free disk, less what other runs have set aside, can't cover the run's microVMs and worktrees. The run still sets its own estimate aside, so a run started after it counts it (see [Disk requirements](../README.md#disk-requirements)). |
| `--skip-codex-check` | Skip the check that the server accepts the host Codex login, for a network that blocks WebSockets but reaches Codex over HTTPS (see [Codex notes](#codex-notes)). An expired access token is still refused. |
| `--resume` | Continue the run with this `--run-id` instead of starting clean (see [Resuming a run](#resuming-a-run)). |
| `--turn-timeout` | Seconds one agent turn may take, overriding the pipeline's `turn_timeout`. |
| `--sbx-service` | Optional. The sbx service's socket, for a runner that runs as its own user rather than the server's: the runner asks the service to do its sbx work (`OMNI_SBX_SERVICE`; see [The sbx service](CLOUD.md#the-sbx-service)). Unset, the runner runs `sbx` itself, as on a host where everything runs as one user. |

## How a run ends

**The exit status says how the run ended:**

| Status | Meaning |
| --- | --- |
| 0 | The run completed, or a pipeline with no `task:` was provisioned. |
| 1 | An error: a preflight refused to start, or the run failed. |
| 2 | A usage error: a bad flag, or a bad setting in `run-runner.sh`. |
| 3 | A review gate blocked the run. |
| 130 | Ctrl-C. |

A blocked run used to exit 0, like a completed one. A run that fails prints
`Error: the run failed: ...` with the reason, not a traceback. An error that
is a fault in the runner itself still prints its traceback.

**A status record says what the run is doing, and how it ended.** It is a JSON
file beside the run's folder, `<worktree_root>/runs/<pipeline>/<run>.status.json`,
so it outlives the folder, which a completed run removes. The runner rewrites
it as the run moves on, so an agent or a person can check on a run without its
console:

| Field | Meaning |
| --- | --- |
| `pipeline`, `run_id`, `pid` | Which run, and the process driving it. |
| `resumed` | Whether this attempt continues an earlier one. |
| `started_at`, `updated_at`, `finished_at` | When, in UTC. |
| `phase` | `starting`, `planning`, `awaiting-approval`, `building` or `finished`. |
| `stage`, `module` | The top-level stage running, and the module of a campaign. |
| `awaiting_approval`, `awaiting_since` | Whether the run waits for you to approve a plan, and since when. |
| `planner_session` | The session the last planner ran in: where to approve. |
| `candidate_digest` | With `--plan-approval digest`, while the run waits: `sha256:` of the plan an approval would approve now. |
| `approval_refused` | With `--plan-approval digest`: why the last approval was refused, until the wait ends. |
| `plan_pull` | With `--plan-approval github`: the last plan pull request opened, kept once its approval is taken. |
| `plan_digest` | `sha256:` of the plan in force, once its planner stage is done. |
| `outcome` | `null` while running; then `completed`, `blocked`, `failed`, `interrupted` or `provisioned`. |
| `blocked_stage`, `published`, `error` | The gate that blocked, what was published, and why the run failed. |

The record belongs to the run once it starts. A resume that is refused, such
as one with no state to continue, leaves the last attempt's record as it was.
A process that is killed, rather than stopped with Ctrl-C, can't write its
outcome: the record then still says it is running, and `pid` names a process
that no longer exists. A run id may not contain `.status.json`,
`.approval.json` or `.plan.md`, so no run's folder can be another run's
record.

## Servers with accounts

A server started with `OMNIGENT_AUTH_ENABLED=1` refuses every request that
carries no token. The runner signs in as a **dedicated, non-admin account**,
from the login `omnigent login` stores, and sends its token with every request.

Machine sign-in, the OAuth client-credentials grant Omnigent added in 0.23.0,
does not work for this. On a server with accounts, the server starts a
session's VM only when the session's owner is a live account, and a machine
client is not one, so the first turn is refused with "session no longer has an
active account owner".

**Once per server:**

1. As an admin, invite a member in the web UI (Members, then "Invite member",
   with admin left off), and register the account from the link, for example
   `pipeline`, with a long random password kept in your password manager.
2. As the OS user the runner runs as, log in with `HOME` pointed at a folder of
   its own, using the server URL exactly as the runner will be given it:

   ```bash
   mkdir -m 700 /path/to/runner-login
   env HOME=/path/to/runner-login omnigent login http://127.0.0.1:6767
   ```

   `omnigent login` also writes a `server:` default into
   `$HOME/.omnigent/config.yaml`. That is why it gets a folder of its own: when
   the runner shares an OS user with the server, the real home holds the
   server's own config.
3. Pass that folder to the runner: `--login-home /path/to/runner-login`.

- **Sign-in happens first.** Before any preflight, the runner checks that the
  login exists, that only its owner can read it, and that it is for this exact
  server URL, then asks the server which account it is. It refuses an admin
  account, because every agent's VM acts as the account that owns its session.
- **Tokens renew themselves.** An access token lasts an hour. The runner renews
  it from the login before it expires, and once more if the server refuses one.
  The renewal token does not change when used, so several runners can share one
  login.
- **A login lasts 30 days**, or whatever the server's
  `OMNIGENT_GRANT_MAX_LIFETIME_DAYS` says, which also applies to every other
  login on the server. When it lapses, the runner stops with the command to log
  in again, and `--resume` continues the run.

The runner's account owns every session the runner creates, and the web UI
lists only the sessions a person owns or was given. So pass
`--share-with <username>` to share each session with whoever watches the run:
a planner with edit access, which answering it takes, and every other session
read-only. A server whose sharing is turned off refuses the grant, and the run
stops at its first session. One whose sharing is limited to read-only refuses
the planner's edit grant, so the run stops at the planner.

A server without accounts needs none of this: leave out `--login-home` and
`--share-with` (with `run-runner.sh`, leave `OMNI_LOGIN_HOME` and
`OMNI_SHARE_WITH` unset), and nothing is sent. Its one local user owns and sees
every session already, so the runner refuses `--share-with` without
`--login-home`. If the server does have accounts, its first refusal stops the
run with what to pass.

## Codex notes

Codex (`codex-native`) agents use the host's Codex login: its access token is
copied into each agent VM, with an inert placeholder in place of the refresh
token, which never leaves the host. A pipeline with any Codex agent checks that
login twice before it provisions a VM, and `omni-sbx-swarm start` does the same
when a Codex agent is bound:

1. **Expiry.** It reads the access token's expiry, refuses if it has passed, and
   warns if it passes within six hours, so a long run doesn't die partway.
2. **The server.** It runs `codex doctor` and reads its authenticated WebSocket
   handshake. The expiry check can't see a login the server has already
   rejected. A dead refresh token passed it, and `codex login status` still
   printed `Logged in`; every Codex turn then failed as a startup timeout.
   `codex doctor` redacts why a handshake failed, so a network that blocks
   WebSockets fails the same way. When the handshake fails, the run is refused
   with both causes named. Pass **`--skip-codex-check`** if Codex works on your
   network over HTTPS and only WebSockets are blocked. If `codex doctor` can't
   run or its report can't be read, the run goes ahead with a warning.

Either refusal names the fix: `codex login --device-auth` on the host.

The login is the server's user's: the server copies the token into each VM. A
runner that reaches sbx through the
[sbx service](CLOUD.md#the-sbx-service) holds no Codex login of its own. It asks
the service for both checks, which reads only the token's expiry and the
handshake's outcome, never the token. Its refusals name the fix as the
service's user, which is the server's.

## Agy notes

Agy (`antigravity-native`) agents need the harvest/proxy-swap auth path — the
one-time `agy /login` on the trusted box and a running token harvester — plus
`agy_enabled: true` in the server's `sandbox` block. The model is pinnable, and
its id carries the reasoning effort as a tier (`model: gemini-3.8-flash-high`);
a separate `effort:` is refused. See
[`ANTIGRAVITY.md`](./ANTIGRAVITY.md).

**The harvester is automatic.** If a pipeline declares any agy agent, the runner
checks the swap secret at startup and, when it is stale, starts
`omni-sbx-agy harvest` itself, blocks until the first refresh lands, and stops it
when the run ends. Without a live harvester the token expires and every agy turn
fails to authenticate *inside agy's own TUI* — which the bridge never surfaces as
a failed session, so the run would simply block to the 30-minute turn timeout and
report a misleading "did not complete."

Only one harvester may poke the trusted box (concurrent pokes race on its token
file), so this is guarded by an exclusive lock. A harvester you started yourself
is detected and waited on, never duplicated. Pass **`--no-auto-harvest`** to
restore the old behavior of refusing with instructions — the right choice when
the harvester runs on a different host.
