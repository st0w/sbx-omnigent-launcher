# Harness CLI versions — what a wedged run gets compared against

The launcher drives three CLIs inside the microVM: `claude`, `codex` and `agy`.
codex and agy are not version-pinned. Claude Code is only when
`sbx.claude_version` is set (see [Pinning Claude Code](#pinning-claude-code-sbxclaude_version)).
An unpinned CLI is free to change behaviour between one run and the next. That is
not theoretical — it has cost this project four separate days:

| What changed | What it looked like |
| --- | --- |
| A codex model was retired | Every turn died at exactly the turn timeout, with no output. The TUI was sitting in a "switch to the new model?" migration picker waiting for a keystroke. |
| Claude Code gained a model-gated `auto` mode | `--permission-mode auto` was silently downgraded to **manual** on Haiku 4.5, and the reviewer blocked on an approval prompt for every tool call. |
| agy's `--model` grammar changed | `gemini-3.5-flash` — valid when the pipeline was written — became `invalid model selection … requires --effort`, killing every agy agent at launch. |
| A model needed a newer Claude Code than the image | Every turn of an Opus 5.5 writer replied `API Error: 400 Claude Code 2.1.266 does not support this model; version 2.1.280 or newer is required`. The reply reached the runner before the server's failed status, so the runner took each turn for success and failed the stage 20 minutes later as a writer that "produced no implementation". The runner now fails such a turn at once and names the pin. |

## Known-good set

Recorded on **2026-11-30**: Omnigent v0.23.0 with image
`ghcr.io/omnigent-ai/omnigent-host:v0.23.0`, `sbx.claude_version: "2.1.325"` and
`sbx.agy_update: true`. The runner read these from each agent's VM after its first
turn, in three pipeline runs across two campaigns on 2026-11-29 and 2026-11-30.
Every run used all three CLIs, and every one read the same versions:

- **claude:** **2.1.325**, the version `sbx.claude_version` pins. A pin also turns
  Claude Code's own updater off in the VM, so this one doesn't drift.
- **codex:** **0.170.0**. Nothing pins Codex: it is whatever the image was built
  with.
- **agy:** **1.5.20**. `sbx.agy_update` installs the newest release when each agy
  VM starts; see [Updating agy](#updating-agy-sbxagy_update).

| CLI | Version |
| --- | --- |
| `@anthropic-ai/claude-code` | 2.1.325 |
| `@openai/codex` | 0.170.0 |
| `agy` (Antigravity CLI) | 1.5.20 |

The models those runs used are not recorded here. The rows below are from
earlier images.

Models confirmed on the v0.20.0 image (the 2026-10-28 set: Claude 2.1.312, Codex
0.164.0, agy 1.4.9), each through a real pipeline turn:

| Harness | Model | Effort | How | Recorded |
| --- | --- | --- | --- | --- |
| `claude-native` | `claude-opus-5-5` | default | a writer turn completed the task, and the verify gate passed on its branch | 2026-10-28 |
| `codex-native` | `gpt-6-astra` | default | a reviewer turn returned `VERDICT: APPROVED` | 2026-10-28 |
| `antigravity-native` | `gemini-4-argon-high` | in the model id | with `agy_update` on: the pane read `Gemini 4 Argon (High)`, agy called Vertex AI, and the reviewer turn returned `VERDICT: APPROVED` | 2026-10-28 |

Earlier rows, on `v0.19.1`:

| Harness | Model | Effort | How | Recorded |
| --- | --- | --- | --- | --- |
| `claude-native` | `claude-opus-5-5` | default | a writer turn completed the task, and the verify gate passed on its branch | 2026-10-25 |
| `codex-native` | `gpt-6-astra` | default | a reviewer turn returned `VERDICT: APPROVED` | 2026-10-25 |
| `antigravity-native` | `gemini-3.8-flash-high` | in the model id | a reviewer turn returned `VERDICT: APPROVED`, on the image's agy 1.1.16 | 2026-10-25 |
| `antigravity-native` | `gemini-4-argon-high` | in the model id | with `agy_update` on (agy 1.4.8): the pane read `Gemini 4 Argon (High)` and the reviewer turn returned `VERDICT: APPROVED` | 2026-10-27 |

Earlier rows, on `v0.13.0`:

| Harness | Model | Effort | How | Recorded |
| --- | --- | --- | --- | --- |
| `claude-native` | `claude-opus-5-5` | default | `claude -p` in a v0.13.0 VM after `npm install -g @anthropic-ai/claude-code@2.1.280` replied `ok`. Before the install, the same VM gave the 400 above. | 2026-09-23 |
| `claude-native` | `claude-fable-5-1` | `xhigh` | the pane banner read `Fable 5.1 with xhigh effort`, on Claude Code 2.1.266 | 2026-09-14 |
| `codex-native` | `gpt-6-astra` | `xhigh` | launch read-back: `model: gpt-6-astra xhigh` | 2026-09-14 |

Read the set out of any running agent VM with:

```bash
sbx exec <sandbox> -- sh -lc '{ claude --version; codex --version; agy --version; } 2>/dev/null'
```

The `2>/dev/null` is not tidiness: codex prints a Node
`[UNDICI-EHPA] Warning: EnvHttpProxyAgent is experimental` line on stderr, and
without the redirect it lands where the version line should be.

The pipeline runner reads the same set out of every session's VM after its first
turn, and again when a turn fails. It records the result under `harness_versions`
in the run state, keyed by session label. It prints a `[versions]` warning when the
CLI a session drives:

- is not the version in the known-good set above (once per CLI per run);
- differs from an earlier session in the same run that drives the same CLI;
- differs from the version that session had at its first turn.

A failed turn's `turns/<label>.pane.txt` also names the installed versions. It notes
when the pane shows an update waiting on a restart, in which case the running
process is older than the version that was read.

### Read it from a guest, never from the host

The workstation's CLIs are not the guest's, and the difference is not cosmetic.
On 2026-09-14 the host had codex **0.148.0** while the v0.13.0 guest had
**0.153.4** — and only the guest's codex knew `gpt-6-astra`. Asking the host
reported a model as unavailable that every agent VM could run. That includes the
server's `/v1/hosts/<host-id>/harnesses/<harness>/model-options`, which proxies to
whichever host it names: point it at the workstation and it answers for the
workstation.

### Previous sets

Add a row whenever the image changes; never overwrite one. When the known-good set
above changes, update `KNOWN_GOOD` and `KNOWN_GOOD_RECORDED` in
`sbx_omnigent/harness_versions.py` to match; a test fails until they agree. The difference between
rows is what a run that wedges right after an upgrade gets compared against.

| Recorded | Image | claude | codex | agy |
| --- | --- | --- | --- | --- |
| 2026-11-30 | `omnigent-host:v0.23.0` + `claude_version: 2.1.325`, `agy_update` on; the same in three runs across two campaigns | 2.1.325 | 0.170.0 | 1.5.20 |
| 2026-10-28 | `omnigent-host:v0.20.0`, no Claude pin, `agy_update` on; Claude updated itself from the image's 2.1.311, agy updated from 1.1.16 | 2.1.312 | 0.164.0 | 1.4.9 |
| 2026-10-25 | `omnigent-host:v0.19.1`, no Claude pin; Claude updated itself in the VM from the image's 2.1.307 | 2.1.310 | 0.163.0 | 1.1.16 |
| 2026-09-23 | `omnigent-host:v0.13.0` + `claude_version: 2.1.280`; agy updated itself in the VM | 2.1.280 | 0.153.4 | 1.2.9 |
| 2026-09-23 | `omnigent-host:v0.13.0` + `claude_version: 2.1.280` | 2.1.280 | 0.153.4 | 1.1.16 |
| 2026-09-14 | `omnigent-host:v0.13.0` | 2.1.266 | 0.153.4 | 1.1.16 |
| 2026-08-19 | `omnigent-host:dev-adcf83cc` (local build) | 2.1.235 | 0.148.0 | 1.1.15 |

## Pinning the image is necessary but NOT sufficient

Omnigent's host image installs `@anthropic-ai/claude-code` and `@openai/codex`
unpinned, deliberately (`deploy/docker/Dockerfile`: *"Unpinned on purpose — the
official image is rebuilt by CI, so it tracks the same latest a laptop install
would get"*). Note the asymmetry: kiro-cli and agy in that same file **are**
pinned, with the rationale *"behaviorally coupled to a specific build"* — which
is exactly as true of codex and claude.

But pinning the image would not be enough, because **these CLIs update themselves
at runtime, inside the VM**:

- agy reported **1.0.10** in one VM and **1.1.15** in another, both built from the
  same image tag on the same day, and **1.2.9** in a VM whose image carried 1.1.16.
  The egress policy then carried a global allow rule for
  `antigravity-cli-auto-updater-…run.app`, which is how. sbx's default rules don't
  include it: once that rule was gone, agy stayed on the image's version.
- A Claude pane was observed showing `✔ Update installed · Restart to apply`
  mid-session; `claude --version` then reported 2.1.236 while the image's
  `node_modules` still held 2.1.235 (its updater installs to a user-local path).

So genuinely freezing a harness means BOTH pinning the package in the image
snapshot AND stopping the in-VM updater — removing the auto-updater host from the
egress policy, or setting whatever disable switch each CLI offers. That is a
deliberate trade: a frozen harness cannot pick up a security fix either. For
codex and agy it has NOT been done here; this file exists so the comparison is
possible when a run wedges.

### Pinning Claude Code: `sbx.claude_version`

Claude Code can be pinned without waiting for a new image. A model can need a
newer Claude Code than the image carries: on the `v0.13.0` image, every turn of
an Opus 5.5 agent failed with `API Error: 400 Claude Code 2.1.266 does not
support this model; version 2.1.280 or newer is required`. That error came back
as the turn's reply, so the run looked like an agent that did nothing.

```yaml
sandbox:
  sbx:
    claude_version: "2.1.280"
```

With it set, every Claude VM runs `npm install -g @anthropic-ai/claude-code@<pin>`
before its host starts (skipped when the image already carries the pin), checks
that `claude --version` then reports it, and fails the VM loudly if not. It also
sets `DISABLE_AUTOUPDATER=1` in the VM's Claude settings, so no VM moves off the
pin mid-run. Codex and agy VMs are untouched.

- The install needs `registry.npmjs.org`, which the default egress allows. A
  custom `sbx.egress_allow` without it is refused at startup.
- Every Claude VM pays for the download.
- Only pipeline and swarm VMs are pinned. A session started from the Omnigent UI
  takes a different path and keeps the image's version.
- Bump the pin deliberately, after a run on the new version, and record it in the
  known-good set above.

### Updating agy: `sbx.agy_update`

The image pins agy, and an agy older than a model doesn't refuse it: it serves a
different one. On the v0.19.1 image, an agent pinned to `gemini-4-argon-high` ran
as `Gemini 3.8 Flash (High)` on the image's agy 1.1.16. The launch check flags it
(`[launch] … a DIFFERENT model`), but the turn still runs on the wrong model.

```yaml
sandbox:
  sbx:
    agy_enabled: true
    agy_gcp_project: <gcp-project-id>   # required with agy_update
    agy_update: true                    # default false
```

With it set, every agy VM runs `agy update` after its egress is applied and before
its host starts, and fails the VM loudly if the update fails. On 2026-10-25 that
took the image's 1.1.16 to 1.4.7 in 8 seconds. Claude and Codex VMs are
untouched.

**How an updated agy signs in.** agy 1.4.x dropped the token file the inert
placeholder is seeded into: it keeps sign-in in the OS keyring, or an encrypted file
store without one, so a placeholder can't be planted. It can instead use Google's
Application Default Credentials (`AGY_ADC_AUTH`), which fetch a token from the
metadata server `GCE_METADATA_HOST` names. So an updated agy VM's host also starts a
small metadata stand-in on `127.0.0.1:18089`, in the same session as the host. It
serves the **same inert placeholder**, and sbx swaps the real token in on the wire as
before; the trusted box, the harvester and the swap secret are unchanged.

- The host passes `AGY_ADC_AUTH`, `GCE_METADATA_HOST`, `GOOGLE_CLOUD_PROJECT` and
  `ANTIGRAVITY_PROJECT_ID` through to agy. Requests go to Vertex AI in
  `agy_gcp_project`, so `agy_update` needs it and is refused without it.
- Proven on 2026-10-25 outside Omnigent: agy 1.4.7 signed in this way and served
  `gemini-4-argon` (`models/gemini-4-argon:streamGenerateContent`, read from agy's
  own log). Then through pipeline reviewer turns on Omnigent v0.19.1 (agy 1.4.8,
  2026-10-27) and v0.20.0 (agy 1.4.9, 2026-10-28): each pane read
  `Gemini 4 Argon (High)` and each review returned a verdict.

- **It's off by default for a reason.** Omnigent pins agy because its bridge drives
  agy's screen, and a newer agy can draw it differently. Run a small pipeline with
  it on before a campaign relies on it.
- **The VM's agy floats.** Each VM gets whatever is newest that day, so expect a
  `[versions]` warning against the known-good set, and versions that differ between
  runs.
- **Two hosts are allowed per agy VM, only while it's on:** the updater,
  `antigravity-cli-auto-updater-974169037036.us-central1.run.app`, and
  `storage.googleapis.com` for the download. Those were the only two an update
  contacted. The updater host is compiled into the image's agy, so a new image can
  name a different one; the update then fails loudly, naming the VM.
- Only pipeline and swarm VMs are updated. A session started from the Omnigent UI
  keeps the image's agy.

### Pinning agy: `sbx.agy_version`

**agy 1.6 broke Omnigent 0.23.0's agy bridge.** With agy 1.6.2 (2026-12-22),
nothing an agy session did reached its chat session: not the instruction, not
agy's steps, not its reply. The terminal pane showed the whole turn, and the
runner waited for a reply that never came. A pipeline judge's `SELECT:` line was
only in the pane. The same judge hung the same way on 2026-12-20, when the
newest release was 1.6.1. 1.5.20 is the last release known to work; the ones
between are untested.

So pin the release instead of floating to the newest:

```yaml
sandbox:
  sbx:
    agy_update: true
    agy_version: 1.5.20
    agy_sha256: <sha256 of that release's agy_cli_linux_x64.tar.gz>
```

- Each agy VM then downloads exactly that release from agy's GitHub releases
  (`google-antigravity/antigravity-cli`), checks it against `agy_sha256`, and
  installs it in place of the image's agy. It is the same asset and check the
  Omnigent image's own agy install uses.
- Read the checksum from the release, not from a download of your own:
  `gh api repos/google-antigravity/antigravity-cli/releases/tags/<version> --jq
  '.assets[] | select(.name == "agy_cli_linux_x64.tar.gz") | .digest'`, without
  its `sha256:` prefix.
- **The VM fails loudly** when the download fails, does not match the checksum,
  holds no agy, or reports another version. It is x86_64 only, like this host.
- **The VM reaches `github.com` and `release-assets.githubusercontent.com`** for
  the download, in place of the updater's two hosts.
- Set both or neither, and only with `agy_update: true`: a pinned agy signs in the
  way an updated one does. The server reads them at startup.

## The operational rule

**A run that times out on the FIRST turn of a harness gets its pane read before
anything else is investigated.**

That rule alone would have saved a full day: three other hypotheses were chased —
all real bugs, none of them the blocker — while the migration picker sat on
screen the whole time. The launcher now captures the pane automatically on a turn
that does not report, to `<run>/turns/<label>.pane.txt`.

The launcher also reads back what a harness actually launched with, after its
first turn, and warns when it differs from what was asked (`[launch] …`). Both
checks exist because none of the three failures above was visible anywhere in the
launcher's own logs.
