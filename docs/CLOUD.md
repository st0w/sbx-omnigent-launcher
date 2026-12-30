# Running on a cloud VM

Pipelines are disk- and memory-hungry: every agent gets its own microVM, every
writer builds into its own host worktree, and a module's peak is measured in
tens of gigabytes. On a laptop that competes with everything else you are doing.
Moving the stack to a dedicated machine removes that contention — but it
has one hard placement constraint and several things that quietly assume a
desktop. This document covers both.

## Everything runs on ONE machine

The sbx daemon, the Omnigent server, the launcher, the runner, and the worktree
roots all live on the same host. That is not a convenience — it is enforced by
how mounts work:

- The runner hands the launcher a **mount sentinel** naming a host path
  (`git@sbxmount:/srv/worktrees/<run>/nodes/<node>#rw`).
- `SbxLauncher._resolve_worktree_path` resolves that path **on its own
  filesystem**, requires it to be an existing directory, and refuses anything
  outside the configured `sandbox.sbx.worktree_root`.

So the process that *creates* the worktrees and the process that *mounts* them
must see the same filesystem. `--worktree-root` (runner) and
`sandbox.sbx.worktree_root` (server) must name the same directory.

Only two things stay off the box:

| Component | Where | Why |
| --- | --- | --- |
| sbx daemon + agent microVMs | the VM | this is what needs the RAM and disk |
| Omnigent server + launcher | the VM | the launcher shells out to `sbx` |
| Pipeline runner | the VM | writes the worktrees the launcher mounts |
| Worktree + canonical roots | the VM's disk | same constraint |
| `agy-auth-trusted` box | the VM | it is an sbx sandbox like any other |
| **The Omnigent UI** | **your browser** | reached over a tunnel (see below) |
| **Your git remote** | **unchanged** | the runner pushes to it over HTTPS |

## Why not Lambda / Cloud Run / Fargate

Serverless is not a fit, for reasons that are structural rather than tunable:

- **sbx boots real microVMs.** Its install ships a Linux kernel, an initrd, and
  a containerd shim; it needs hardware virtualization. Serverless runtimes are
  themselves guests (Firecracker, gVisor) and do not expose `/dev/kvm`.
- **Runs last hours**, not minutes — a multi-module campaign runs for a day or
  more, with a human approving plans partway through.
- **A large persistent writable filesystem is load-bearing.** The runner clones
  and commits into worktrees the launcher bind-mounts; a single compiled node's
  tree can exceed 8 GB. Ephemeral container disk cannot hold it, and a compile
  over a network filesystem is painfully slow.
- **The server holds long-lived SSE streams and in-memory session state.**
  Scale-to-zero or multi-instance routing kills a turn mid-flight.
- **The trusted Antigravity box is persistent state** that must survive between
  runs.

Use a VM (or bare metal). One of them.

## Machine shape

**Ready-made for AWS:** [`deploy/aws/`](../deploy/aws/) is Terraform for
exactly this shape — one private host with nested virtualization enabled,
Session Manager access, no inbound rule, encrypted 500 GB volume.

### Virtualization

sbx runs each agent in a **microVM**, not a container, and on Linux that
microVM is launched by KVM — Docker's Ubuntu install adds you to the `kvm`
group, and the architecture post is titled *Why MicroVMs*. The host
therefore needs real processor virtualization extensions.

"Docker runs fine on a small instance" is not evidence about this. A
container shares the host kernel and needs no virtualization at all, which
is precisely the isolation property sbx declines to rely on.

That requirement does **not** imply bare metal any more. Older guides
(including Arm's, which flatly says *"KVM requires bare metal and does not
work on virtual machines"*) predate **nested virtualization** being widely
available, and that is now the normal answer on every major cloud:

- **AWS** — since **February 2026**, nested virtualization on ordinary
  virtual instances, all commercial regions, no extra cost. Enabled as a CPU
  option (`--cpu-options NestedVirtualization=enabled`, or
  `modify-instance-cpu-options` on a *stopped* instance). Restricted to the
  Intel/x86_64 list — C7i/M7i/R7i/I7i, the 8i families and their flex/d
  variants — so **Graviton and T-family will not work**. Terraform in
  [`deploy/aws/`](../deploy/aws/) sets it.
- **GCP** — nested virtualization on **N2** and similar Intel families
  (**not** E2 or N2D). Minimum CPU platform Intel Haswell, AMD unsupported,
  x86_64 only, and the image needs the free `enable-vmx` license.
- **Azure** — Dv3/Ev3 and later.
- **Bare metal** (Hetzner, OVHcloud, …) — always works, no flag needed, and
  worth evaluating if the workload turns out to be latency-sensitive; AWS
  says as much. A build host is throughput-bound, so nested is normally
  fine. It is also **far cheaper**: see the cost comparison in
  [`deploy/aws/README.md`](../deploy/aws/README.md#is-aws-the-right-answer-at-all),
  where a dedicated box lands around a fifth of the equivalent cloud
  instance with better cores and local NVMe. (Equinix Metal is no longer an
  option — it shut down on 30 June 2026.)

Verify on the target host **before** installing anything:

```bash
sudo apt-get install -y cpu-checker && kvm-ok
ls -l /dev/kvm
```

Do not rely on `sbx diagnose` for this — it checks the CLI, daemon, storage
and authentication, and passes happily on a host that cannot start a single
sandbox. A machine without KVM fails at the first agent, not at
provisioning time.

### Sizing

Start from the pipeline's own preflight (`preflight_disk`) and then add margin,
because the per-unit defaults are deliberately conservative rather than
accurate for every project:

- **Disk** — the preflight's estimate is a floor. A compiled project's build
  trees dominate: a single node's `target/` can pass 8 GB, and a coverage gate
  produces a second full tree. The sbx image store grows with concurrent
  sandboxes and is reclaimed when they are removed. Provisioning several
  hundred GB is cheaper than debugging a host that filled mid-run — when the
  host fills, guest filesystems remount **read-only** and agents fail with
  opaque I/O errors rather than anything naming disk.
- **RAM** — see the next section; this is the number most likely to bite.
- **CPU** — build parallelism inside a guest defaults to its CPU count, so
  CPUs and memory are coupled. See below.

## Sizing the microVMs

Two server-config keys control what every agent sandbox gets. Both are optional
and **both default to values derived from the host**, which is why the same
pipeline behaves differently on a laptop and on a build server:

```yaml
sandbox:
  sbx:
    cpus: 4            # int; omitted/0 = every host CPU
    memory: '12g'      # string; omitted = 50% of host memory, capped at 32 GiB
```

The defaults are the trap. `cpus` unset means each guest sees **every host
CPU**, and most build tools set their job count from the CPU count — so a
workspace build runs that many compiler and linker processes at once, each
holding memory, inside a guest whose limit is only half the host. That
combination is the usual cause of an OOM-killed linker.

Two consequences worth internalizing:

- **Lowering `cpus` lowers peak memory**, because it lowers build parallelism.
  It is often the more effective knob of the two.
- **Raising `memory` beyond half the host is counterproductive** when several
  sandboxes run concurrently. Size it against *peak concurrent sandboxes*, not
  against one.

Pin both explicitly on a shared host. Leaving them to derive from the hardware
means behavior changes silently when you move machines.

Both keys are server-side: **changing them requires a server restart.**

## The host-wide VM budget

Every VM on the host is charged its own memory against one budget: the
host's memory less `sandbox.sbx.vm_memory_reserve` (default `8g`). That
covers the server's agent sessions and every pipeline runner's VMs, so
campaigns of several projects can run at once without asking for more
memory than the host has. A VM is charged its memory *limit*, not what
it uses, so the budget never overcommits however much a guest grows.

```yaml
sandbox:
  sbx:
    memory: '6g'               # what each session VM is charged
    vm_memory_reserve: '8g'    # kept for the host, the server, sbx
    worktree_root: /path/to/worktrees
```

- The server works the budget out at startup and publishes it in
  `<worktree_root>/.sbx-omnigent-vms/`. The folder must be owned by the
  server's user and writable by no one else (mode `750`).
- Each user that takes room files its leases in its own subfolder,
  named by its uid (`.sbx-omnigent-vms/<uid>/`), owned by it and
  writable by no one else. Everyone reads every subfolder, so every VM
  is counted, but each user writes and removes only its own. A
  subfolder, or a lease in it, owned by another uid than the one it is
  named for is refused.
- The server makes its own subfolder and the lock file. A runner that
  runs as the server's user shares the server's subfolder. A runner
  that runs as another user needs:
  - its subfolder made for it, since only the folder's owner can
    create anything there:
    `install -d -o <runner-user> -g <budget-group> -m 2750 <worktree_root>/.sbx-omnigent-vms/<runner-uid>`;
  - read access to the folder and every subfolder, through the
    folder's group (`<budget-group>` above, with the server's user and
    every runner user in it);
  - a worktree root owned by the server's user and writable by no one
    else. Otherwise whoever could write there might have made the
    budget folder in the server's place, and the runner refuses it.
- The server removes leases left at the top of the folder by a
  launcher from before subfolders when it starts: a restart ended every
  VM they could name.
- A VM with no room waits. A pipeline runner waits for room before it
  asks the server for each agent session, for as long as it takes, and
  logs `[budget] ... waits for memory` every five minutes while it
  does. The server's launcher then creates that VM on the room set
  aside, without waiting.
- A session no runner set room aside for (one started from the UI)
  waits at most a minute, then fails its launch, rather than outlast
  Omnigent's own wait for a launch.
- A run keeps a writer that a review or the gate can loop back to up and
  idle, holding its room. When any VM of the run has waited ten minutes for
  room, the run frees those idle writers (again each further ten minutes), so
  two runs cannot wait on each other forever. A loop-back to a freed writer
  boots a new session on the same worktree, without the old conversation.
  See "A writer kept for a loop-back is freed when room runs short" in
  `docs/PIPELINES.md`.
- A runner sets no limit of its own on how many of its nodes run at once:
  every node of a `parallel:` block starts together, and the budget decides
  how many VMs come up.
- The runner's own sandboxes wait the same way: the verify gate's
  (charged `verify.memory`), an image build's (charged
  `image.memory`), and the egress check's (always `1g`). A gate or a
  build with no `memory` is charged sbx's default, half the host up to
  32 GiB, so set one.
- A runner refuses to start when the server has published no budget:
  restart the server so it publishes one.
- A lease ends by itself: when sbx stops listing its VM, or when the
  process that took it exits. A runner that crashes frees what it
  held. sbx lists only the calling user's sandboxes, so a created VM of
  another user is counted until that user finds it gone. A runner that
  reaches sbx through the sbx service (below) judges the server's VMs
  by the service's listing. The kernel names the user who sent it: the
  runner has it attach the sender's credentials to the reply
  (`SO_PASSCRED`). The socket's own peer credentials would not do,
  since under socket activation they name systemd, which made the
  socket, and then none of the server's VMs would ever end.
- A lease or reservation lives only while its process runs as the uid
  whose subfolder holds it, so nobody can tie room to another user's
  process.
- Every user of the budget must be able to see the other users'
  processes. With `/proc` mounted `hidepid`, or a unit with
  `ProtectProc=`, they would look ended and stop being counted, so the
  runner or server refuses instead.
- When the server's launcher takes over room a runner of another user
  set aside, it cannot remove that runner's record: its VM's lease
  names it instead, and it is no longer counted. The runner removes it
  the next time it gives room back.
- Sandboxes made outside the launcher (for example the agy trusted box)
  are not charged. Size the reserve to cover them.

At a 6 GiB session VM, a 64 GiB host with the default reserve holds
nine VMs at once.

## The sbx service

Optional. Skip this section if the server and every runner run as one
OS user: that needs no service, and the runner runs `sbx` itself.

The service is for a host where each project's runner runs as its own
user, so that one project's agents cannot reach another's. There only
the server's user runs `sbx`: a runner gets no `kvm` and no control of
sbx's policy. `omni-sbx-service` runs as the server's user and does a
runner's sbx work over a local Unix socket. Point a runner at it with
`--sbx-service <socket>` (or `OMNI_SBX_SERVICE`). A runner without it
runs `sbx` itself, as before.

- systemd starts the service from a socket unit, which sets the
  socket's path, owner and mode. The service never makes or removes the
  socket.
- It knows each caller from the socket's peer credentials, which the
  kernel records, and answers only the users its config names. Anyone
  else is refused before a byte of the request is read.
- Its config is owned by root, in a folder owned by root, and neither
  is writable by anyone else; otherwise it refuses to start. It names
  the server's `sbx.worktree_root`, and each runner's user, project
  and run root:

  ```yaml
  worktree_root: /path/to/worktrees
  runners:
    - user: run-example
      project: example
      run_root: /path/to/runs/example
  ```

  No two runners share a user, a project or a run root, and no run
  root lies inside another or holds the worktree root. A project name
  is at most 32 characters, and none may be another's followed by a
  dash (`example` beside `example-two`), since VM names carry it.
  Root and the service's own user are refused: they run sbx
  themselves.
- A request names what it wants done, never an sbx command: the
  service builds every command itself.
- Each VM it makes for a runner is guarded the same way:
  - Its name must be `<kind>-<project>-...` for the caller's project,
    so a runner cannot touch another project's sandbox or the
    server's. The service removes only a sandbox its own create made.
  - The runner sets room aside on the [VM budget](#the-host-wide-vm-budget)
    with a claim naming the sandbox, and the service's VM takes that
    claim over, as a session VM does. A runner that set no room aside,
    or too little, is refused: no runner gets a VM past the budget.
  - What it may reach is the operator's `egress_allow`, which the
    service reads from the worktree root itself. A runner cannot name
    an allowlist.
- It names a [pipeline image](PIPELINES.md#a-prebuilt-toolchain-image)
  itself, from the recipe it builds, so a runner cannot save a build
  under a name another project's pipeline boots. The runner records
  that name for its agent VMs. Plugins come from the Claude Code
  installs of the user the service runs as. One build of a name runs
  at a time, and a runner asking about an image waits for a build of
  it already under way; builds of different images never wait for
  each other.
- At most 32 requests are answered at once, and at most 8 of any one
  runner's, so one project cannot keep another waiting.
- Every request and refusal is logged with the caller's user, and with
  the sandbox a request makes.
- It runs the [verify gate](PIPELINES.md#verification--the-one-check-the-orchestrator-makes-itself).
  The runner packs the gate's clean clone as a tar, with its own
  access to its own files, and sends it after the request, at most
  4 GiB. The service writes it to a private folder under the worktree
  root and copies it into the gate's VM, which mounts nothing of the
  host's. The service never reads a folder the runner controls and
  never unpacks the tar itself: only the VM does. A step's whole
  output comes back cut to its last 256 KiB.
- It reads a runner's agent VMs for it: the TUI pane, the harness CLI
  versions, and whether the guest's runner log shows an
  authentication failure. Each is a script the service holds. The
  server makes and names agent VMs, so a VM is the runner's only when
  `sbx ls --json` lists a folder it mounts under the runner's run
  root. The server resolves links before it mounts a worktree, so a
  link in a run root counts as where it leads. Only the matched
  phrase of the runner log is sent back (such as `401 unauthorized`),
  never a line of it: a line can carry a token. A runner whose reads
  are refused says why once, and runs on without them.
- A run root must be the folder the runner's `--run-root` names,
  written as its real path, with no link in it. For a runner without
  `--run-root`, it is `<worktree_root>/runs/<pipeline>`, the folder
  its pipeline's runs live in.
- It tells a runner about the host sbx runs on, in numbers only: the
  free space where sbx keeps its VM images (under the service user's
  home, not the runner's), how many images sbx holds and their size,
  whether agy's token harvester runs and how fresh its token is, and
  when its user's Codex access token expires.
  The disk check and the disk metrics measure there, and a disk
  refusal names leaked VM images as it does for a runner that runs
  sbx.
- The service's user runs the
  [agy harvester](../README.md#antigravity-token-harvester-omni-sbx-agy).
  A runner through the service never starts one, since it has no sbx:
  an agy pipeline is refused when none runs as the service's user,
  waits up to three minutes for a refresh that is due, and checks the
  token's age before each agy turn as before.
  `--skip-agy-check` still skips the check.
- The server copies its own user's Codex access token into each Codex
  agent VM, so the runner holds no Codex login. It asks the service
  when that token expires and whether the Codex server accepts the
  login (`codex doctor`), and checks both before any VM as a runner
  that runs sbx itself checks its own. The service never sends the
  token, or why it could not read one. Sign in to Codex as the
  service's user (`codex login --device-auth`), never as a runner.
  `--skip-codex-check` still skips only the second check.
- It gives a runner back what its agent VMs wrote. sbx writes the
  files a VM changes as the service's user, with the mode the VM gave
  them and without the default ACL of the folder they land in, so the
  runner could not read them and its `git add` failed. Before the
  runner's git reads or changes a worktree a VM may have written (a
  commit, each check of whether it holds work, each poll of the wait
  for a writer to settle, a removal), it asks the service to share
  that worktree. The service gives the runner's user read and write,
  and passage through folders, on what its own user owns there:
  - only under the caller's run root, which comes from the service's
    config, never from the request;
  - folder by folder from a handle on the run root, never following a
    link or crossing into another filesystem;
  - only plain files and folders, never a file with a second hard
    link, which could be another name for one of the service user's
    files elsewhere;
  - for that runner's user alone: the owning group and others keep
    what they had.

  Each share is logged with its path and how many files and folders
  gained access.
- Every piece of sbx work a runner does goes through it. Its systemd
  units are in `deploy/host/`; see
  [A runner per project](#a-runner-per-project) for setting it up.

## Which folders a session may mount

Optional, like the service. A pipeline session asks the server to
mount a worktree by its path, and with one user the server checks
only that it lies under `sandbox.sbx.worktree_root`. With a runner per
project, that would let one project's runner have a VM mount another
project's worktree, so the server ties each mount to the session's
owner. Map each runner's Omnigent account to its project's run root:

```yaml
sandbox:
  sbx:
    worktree_root: /path/to/worktrees
    run_roots:
      run-example: /path/to/runs/example
```

- A session of an account listed there mounts only a folder under its
  own run root, which may lie outside `worktree_root`.
- Any other session mounts only under `worktree_root`, outside every
  run root.
- Links are resolved before the check, so a link in a run root counts
  as where it leads, and a run root itself is never mounted.
- The server learns a session's owner through Omnigent's per-user
  credential hook for sandbox launchers. Omnigent replaces that hook's
  resolvers when a connection provider that acts as its user (such as
  Databricks) is configured. The server then cannot learn the owner,
  and while `run_roots` is set every mount is refused rather than
  allowed.
- The runner keeps the project's runs, mirrors and records in the
  folder its `--run-root` names (see the flag in
  [PIPELINES.md](PIPELINES.md)), and the sbx service's config names
  that runner's run root too (by OS user). Give a project the same
  folder in all three places. A runner without `--run-root` keeps its
  runs in `<worktree_root>/runs/<pipeline>`, so that is the folder to
  name for it.
- The runner refuses a run root that is not its own user's, or that
  any other user may write. The server's user must still write the
  worktrees in it, since the VMs it runs write there: grant that with
  a group holding only the runner's user and the server's, or with an
  access-control list naming the server's user.

## A runner per project

Optional: the setup for a host where each project's runner runs as an
OS user of its own (see [IDENTITIES.md](IDENTITIES.md) for both ways
of running, and for a project's interactive agents). Everything here
runs as root.

**Once per host: the sbx service.**

1. Install the launcher into the server's venv, and check that
   `/path/to/venv/bin/omni-sbx-service` exists: an editable install
   made before the service existed needs installing again. Link it
   where the unit expects it:

   ```bash
   ln -s /path/to/venv/bin/omni-sbx-service /usr/local/bin/omni-sbx-service
   ```

2. Copy `deploy/host/omni-sbx-service.socket` and
   `deploy/host/omni-sbx-service.service` to `/etc/systemd/system/`.
   They assume the server runs as `omni`: if not, change `SocketUser=`,
   `User=` and `Group=` with `systemctl edit`.
3. Write the service's config, `/etc/omni-sbx/service.yaml`, owned by
   root in a folder owned by root, with no runners yet:

   ```yaml
   worktree_root: /path/to/worktrees
   runners: []
   ```

**Once per project.**

1. Make the folder the run roots go in, owned by root and writable by
   no one else, unless you keep them under the worktree root. Then run
   `deploy/host/setup-runner.sh`:

   ```bash
   install -d -m 0755 /path/to/runs
   deploy/host/setup-runner.sh example /path/to/runs/example /path/to/worktrees omni
   ```

   It makes the user `run-example`, its run root (read and write for
   the server's user too, whose VMs write the worktrees there), its
   subfolder of the [VM budget](#the-host-wide-vm-budget), and a
   folder for its Omnigent login. It adds the runner and the server's
   user to the group `omni-runners`, which reads the budget and may
   connect to the service's socket. It refuses a project name the
   service would refuse, a path written through a link, a run root
   that holds the worktree root, a folder above the run root that
   others could change, and a runner in `kvm`, `sudo` or the server's
   group. It is safe to run again.
2. Do what it prints, in order:
   - add the runner to the service's config (`user`, `project`,
     `run_root`) and the runner's account to the server's
     `sandbox.sbx.run_roots`;
   - restart the server, and start or restart the service
     (`systemctl enable --now omni-sbx-service.socket`; `systemctl
     restart omni-sbx-service` once it runs): the server's user has
     joined `omni-runners`, which a running process does not see;
   - invite the account `run-example`, the OS user's own name, in the
     web UI (admin off), register it, and sign it in as the runner,
     with the login folder as `HOME` (see "Servers with accounts" in
     [PIPELINES.md](PIPELINES.md#servers-with-accounts)).
3. Give `run-example` read access to what only this project's runner
   needs: the project's checkout (its pipeline's `repo:`), its publish
   token (named `run-example` on GitHub too, so the runner has one name
   everywhere), and an environment file for `scripts/run-runner.sh`,
   owned by root, in the runner's group, mode 0640:

   ```bash
   OMNI_SBX_SERVICE=/run/omni-sbx/service.sock
   OMNI_SBX_RUN_ROOT=/path/to/runs/example
   OMNI_WORKTREE_ROOT=/path/to/worktrees
   OMNI_LOGIN_HOME=/var/lib/run-example/omnigent-login
   ```

   with the other settings the script's header lists. Leave
   `OMNI_CANONICAL_ROOT` out: the mirrors then go in
   `/path/to/runs/example/canonical`.

   The runner clones the checkout through git's own transport
   (`--no-local`), which needs no `safe.directory`. Never add one for
   the runner: it would let the checkout's config, which the project's
   agents can change, run commands as the runner, which holds the
   publish token.

**Checks that prove each boundary**, as the runner's user
(`runuser -u run-example -- <command>`):

- It cannot use KVM, so it cannot boot a VM itself:
  `bash -c 'test -r /dev/kvm || test -w /dev/kvm'` fails. That is
  bash's own `test`, which asks the kernel. `/usr/bin/test` is Rust
  coreutils on some systems, and reads only the mode bits, so it
  misses access an ACL entry grants.
- It cannot list the worktree root (`ls /path/to/worktrees` is
  refused) or write in it, and it cannot remove another user's VM
  budget records.
- It cannot read another project's run root, and another project's
  runner cannot read its.
- A user outside `omni-runners` cannot connect to
  `/run/omni-sbx/service.sock`, and a member the service's config does
  not name is refused (the service logs it).
- A run started through `scripts/run-runner.sh` with the environment
  file completes. Its session VMs mount worktrees under its run root
  (the server logs each `sbx mount`), and the files the VMs write
  there can be changed by the runner once the service has shared them
  (the service logs each `share-tree`).

## Runs an agent starts

Optional, on top of [a runner per project](#a-runner-per-project): a
project's agents may start a fresh run of the project's pipeline, and
nothing more. The agent runs

```bash
systemctl start omni-example-campaign@<run-id>.service
```

and chooses only the run id. polkit lets `agent-example` start that
unit's instances and do nothing else: not stop, restart or reload them,
not start another project's runs or any other unit, and not change
systemd's environment or unit files. The run itself is fixed by root:

- It runs as `run-example`, with the settings of
  `/etc/omni-campaign/example.env`, which only root reads. Nothing from
  the agent's environment reaches it.
- It reads the pipeline, and the code it builds on, from the publish
  repo's default branch on GitHub (see "The pipeline and the code from
  GitHub" in [PIPELINES.md](PIPELINES.md#the-pipeline-and-the-code-from-github)),
  so it does only what was reviewed and merged. A pipeline file on the
  host is refused, since an agent might change it.
- Its plan is approved only by your review on GitHub (see "Approval on
  GitHub" in [PIPELINES.md](PIPELINES.md#approval-on-github)). In the
  planner session the agent could type `APPROVED` itself.
- It is a fresh run: a run id any of the project's pipelines has run
  under is refused, whether that run is going or finished. A run that
  finished cleanly leaves no folder, so its records beside where the
  folder was (`<run-id>.status.json` and the like) mark it. Resuming a
  run, keeping its VMs or stopping it is yours, as root or with
  `scripts/run-runner.sh`.

The publish token must not act as you, or the runner refuses to start:
anything holding it could approve the plan. A GitHub App's installation
token never does (see "Publishing as a GitHub App" in
[PIPELINES.md](PIPELINES.md#publishing-as-a-github-app)).

The start waits for the runner's checks. The unit is `Type=notify`, so
`systemctl start` returns only once the runner has signed in, read its
pipeline and passed its disk, Codex and agy checks. A refusal there, an
expired Codex login or an agy harvester that needs a new login say,
fails the agent's start. Before this, the start returned 0 and the run
ended seconds later, and the agent, which cannot read the journal, found
out only when no planner came. The egress check and the image build come
after the start returns, since they can take minutes, so a failure there
ends a run the agent was told had started. A runner that has not passed
its checks in 15 minutes is stopped, and the start fails.

**Once per project**, as root, after the runner and the agent's account
are set up:

1. Write the environment file. It holds every setting
   `scripts/run-runner.sh` takes (its header lists them), and these
   four as shown. Quote a value with a space in it:

   ```bash
   install -d -m 0755 /etc/omni-campaign
   install -m 0600 /dev/null /etc/omni-campaign/example.env
   ```

   ```bash
   OMNI_PIPELINE_IN_REPO=omnigent/pipeline.yaml
   OMNI_PLAN_APPROVAL=github
   OMNI_PLAN_APPROVER=<your numeric GitHub user id>
   OMNI_SBX_RUN_ROOT=/path/to/runs/example
   OMNI_PUBLISH_REPO=https://github.com/org/example
   OMNI_SBX_SERVICE=/run/omni-sbx/service.sock
   OMNI_WORKTREE_ROOT=/path/to/worktrees
   OMNI_LOGIN_HOME=/var/lib/run-example/omnigent-login
   OMNI_SHARE_WITH=<your Omnigent username>
   OMNI_LAUNCHER_PY=/path/to/venv/bin/python
   OMNI_SERVER=http://127.0.0.1:6767
   PUBLISH_TOKEN_CMD='/path/to/command printing the token'
   ```

   Leave `OMNI_PIPELINE` out: the run refuses it.
2. Install the unit and the polkit rule from the deployed launcher
   checkout, the one whose venv `OMNI_LAUNCHER_PY` names:

   ```bash
   /path/to/launcher/deploy/host/setup-campaign.sh example /path/to/launcher
   ```

   It installs `/etc/systemd/system/omni-example-campaign@.service`,
   reloads systemd, and only once systemd sees that template installs
   `/etc/polkit-1/rules.d/05-omni-example-campaign.rules`; polkit reads
   the rule at once. polkit runs rules in the order of their names and
   takes the first answer, so the `05` puts it ahead of any rule of
   your own that refuses the agent everything it does not list. It
   answers nothing but the start, so such refusals stand. It refuses a
   checkout, or a folder above it, that anyone but root may change,
   since the run executes its code with the publish token, and an
   environment file anyone but root may read or change. Run it again
   after updating the launcher, so the unit matches the checkout.

**Checks**, with a run id no run has used:

- As the agent, `systemctl start omni-example-campaign@<run-id>.service`
  returns once the runner's checks pass, `systemctl show -p Type -p
  ActiveState omni-example-campaign@<run-id>` says `notify` and
  `active`, and `journalctl -u omni-example-campaign@<run-id>` shows the
  runner reading the pipeline from GitHub and waiting for your review
  of the plan.
- As the agent, `systemctl stop` of that run, `systemctl start` of
  another project's run or of any other unit, and `systemctl
  set-environment` are refused.
- As the agent, `systemd-run --unit=omni-example-campaign@probe.service
  /bin/true` fails with "was already loaded or has a fragment file".
  systemd asks polkit the same question for a transient unit as for a
  start, and refuses the name only because the template provides it:
  without the template the agent could run a command of its own, as
  root, under that name. The rule therefore says yes only while the
  template file is there.
- As the agent, starting the same run id again fails at once: the unit
  makes its checks before the run starts, so a refusal fails the
  agent's `systemctl start` (the agent cannot read the journal, which
  names the reason).

**To undo it**, remove the rule first, so no agent can start a run and
no yes outlives the template, then the unit:

```bash
rm -f /etc/polkit-1/rules.d/05-omni-example-campaign.rules
rm -f /etc/systemd/system/omni-example-campaign@.service
systemctl daemon-reload
```

## Reaching the UI without exposing it

The human approves plans and answers the planner in the Omnigent UI, so you
need to reach the server from your workstation. **Do not publish its port.**

Two facts make this non-negotiable:

- The server's API creates sandboxes and runs code. An open port is remote code
  execution as whoever holds it.
- **The runner does not send a bearer token.** It constructs its session client
  with no credential, so the server it talks to cannot be requiring one. (The
  `omni-sbx-swarm` CLI does support `OMNI_TOKEN`, but the pipeline runner does
  not use it.)

Keep the listener on loopback and reach it through an authenticated tunnel.
Confirm what it is bound to with `ss -lntp` (or `lsof -nP -iTCP:6767`) — you
want `127.0.0.1`, not `0.0.0.0`.

Pick whichever fits your environment:

| Approach | Notes |
| --- | --- |
| **SSH local forward** | `ssh -N -L 6767:localhost:6767 user@host`, then browse `http://localhost:6767`. Zero infrastructure; needs an open SSH path. |
| **Tailscale / WireGuard** | Device-identity mesh; no public ingress at all. Good when several people need access. |
| **GCP IAP TCP forwarding** | `gcloud compute start-iap-tunnel <vm> 6767 --local-host-port=localhost:6767`. No public IP and no open firewall port; access is IAM-governed and audited. |
| **AWS SSM Session Manager** | `aws ssm start-session --document-name AWS-StartPortForwardingSession …`. Same shape as IAP: IAM-governed, no inbound rules, no SSH keys. |
| **Azure Bastion** | Native tunneling to a VM with no public IP. |
| **Cloudflare Access / other identity proxy** | Adds SSO in front of the port. Only reasonable option if you genuinely need browser access without a client-side tunnel. |

The cloud-native options (IAP, SSM, Bastion) are worth preferring over raw SSH
where available: access is tied to an identity you already manage, revocation
is immediate, and there is an audit trail. All of them also let you drop
inbound firewall rules entirely.

If the box needs no inbound access at all, do that — every option above except
the identity proxy works with a fully closed ingress.

## Secrets on a headless host

**Publishing identity.** The runner takes `--publish-token-file` or
`--publish-token-command`; the token never appears in argv, and it is injected
only into the `git push` and PR-creation steps. `--publish-token-command` runs
an arbitrary command, so it adapts to whatever the host has:

```bash
# a file, mode 0600, owned by the run user
--publish-token-file /etc/omnigent/publish.token

# or a secret manager
--publish-token-command 'gcloud secrets versions access latest --secret=pipeline-pat'
--publish-token-command 'aws secretsmanager get-secret-value --secret-id pipeline-pat --query SecretString --output text'
--publish-token-command 'vault kv get -field=token secret/pipeline-pat'
--publish-token-command 'pass show pipeline/github-pat'
--publish-token-command 'secret-tool lookup service pipeline-pat'
```

Desktop keychain helpers do not exist on a headless server — if your current
invocation calls one, it must be replaced before the first publish, or the run
falls back to whatever identity `gh` is authenticated as.

**Scope the token to what it needs.** It pushes branches and opens pull
requests on one repository; nothing more.

## First-run setup on a fresh host

Several pieces of state live on the machine rather than in the repository, and
none of them migrate with a `git clone`.

### sbx network policy

The default allowlist does not include everything a real build needs. Package
mirrors, language toolchain hosts, and your git forge are all host-level policy
and must be re-applied:

```bash
sbx policy ls                                  # what is already allowed
sbx policy allow network <host>:<port>         # add what your builds require
```

Per-pipeline rules also come from `sandbox.sbx.egress_allow` in the server
config and from the verification gate's own allowlist; the global policy is
additive to those, not a replacement.

### Coding-harness authentication

Subscription-based harnesses authenticate per host. Complete that setup on the
new machine before the first run, or every agent turn fails unauthenticated.

### The Antigravity trusted box

This is the most awkward step on a headless host, because it ends in a browser
consent flow:

```bash
omni-sbx-agy bootstrap                # creates the trusted box, scopes egress
sbx exec -it agy-auth-trusted agy     # run '/login' inside it
```

The consent URL must open in a browser that can reach the callback. With the
SSH (or IAP/SSM) tunnel already in place, forward the callback port as well and
complete the flow in your local browser. Budget time for this; it is
interactive and cannot be scripted.

Two follow-on notes:

- The trusted box's workspace defaults to a path under the system temp
  directory. Hosts that clear that directory on boot will strand the box, and
  the harvester will report a sandbox that cannot start. Point `--workspace` at
  a **persistent** directory when bootstrapping on a server:
  `omni-sbx-agy bootstrap --workspace /var/lib/omnigent/agy-ws`.
- The server starts a token harvester itself when agy is enabled and stops it
  when it exits (a pipeline run does the same when none is running), so there
  is no second background command to remember.

## Keeping a run alive

The runner is a foreground process that owns the whole campaign. A dropped SSH
session will take it down, and while `--resume` makes that recoverable, it is
not free — an interrupted review round is re-run from scratch.

Run it under a multiplexer or a service manager:

```bash
tmux new -s pipeline
# … start the runner, then detach with Ctrl-B D
tmux attach -t pipeline          # reattach later, from anywhere
```

`screen` works identically. For unattended operation a `systemd` unit is
better still — it survives reboots, captures output to the journal, and can be
restarted without a shell. Either way, **do not** run it bare over SSH.

Note that the run is not fully unattended regardless: an interactive planner
blocks for human approval in the UI. Plan to be reachable, or pass
`--no-interactive-plan`.

## Migration checklist

- [ ] Instance supports hardware virtualization; `sbx diagnose` passes.
- [ ] Disk provisioned well past the preflight estimate.
- [ ] `sandbox.sbx.cpus` and `sandbox.sbx.memory` pinned explicitly.
- [ ] `sandbox.sbx.worktree_root` equals the runner's `--worktree-root`.
- [ ] Server listening on loopback; verified with `ss -lntp`.
- [ ] Tunnel working (SSH / Tailscale / IAP / SSM / Bastion); no inbound port.
- [ ] Publish token available via file or secret-manager command.
- [ ] Coding-harness authentication completed on the host.
- [ ] `omni-sbx-agy bootstrap --workspace <persistent path>` plus `/login`.
- [ ] sbx network policy rules re-applied for your toolchain and git forge.
- [ ] Runner started under tmux/screen/systemd.
- [ ] A short pipeline run all the way to publish, before a real campaign.
