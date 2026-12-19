#!/bin/sh
# Run an Omnigent pipeline with the sbx runner. Works for any pipeline and
# from any directory:
#
#   run-runner.sh --run-id <campaign>-<attempt> [--resume] [--keep]
#
# This file carries no absolute paths, no usernames, no secret-store names
# and nothing specific to one pipeline. Everything arrives through the
# environment, and every required variable fails loud if unset rather than
# defaulting to something that only works on one machine or for one
# pipeline.
#
# ENVIRONMENT. Per pipeline, OMNI_PUBLISH_REPO and one of the other two:
#
#   OMNI_PIPELINE      The pipeline definition (its pipeline.live.yaml).
#   OMNI_PIPELINE_IN_REPO
#                      The pipeline's path inside OMNI_PUBLISH_REPO, such
#                      as omnigent/pipeline.yaml, in place of
#                      OMNI_PIPELINE: the pipeline and the code the run
#                      builds on are read from the repo's default branch
#                      on GitHub, at one commit, so a run does only what
#                      was merged there (see "The pipeline and the code
#                      from GitHub" in docs/PIPELINES.md).
#   OMNI_PUBLISH_REPO  https://github.com/ URL of the repo the run publishes
#                      its branches to.
#
# Per machine (PUBLISH_TOKEN_CMD per pipeline instead, if the publish repos
# need different tokens):
#
#   OMNI_LAUNCHER_PY   Python interpreter of the sbx-omnigent-launcher venv.
#   OMNI_SERVER        http:// or https:// URL of the Omnigent server.
#   OMNI_CANONICAL_ROOT
#                      Root of the canonical mirrors. Optional with
#                      OMNI_SBX_RUN_ROOT, which keeps them inside the run
#                      root; required without it.
#   OMNI_WORKTREE_ROOT Must equal sandbox.sbx.worktree_root in the
#                      server's config.yaml. Runs go in its
#                      runs/<pipeline> folder unless OMNI_SBX_RUN_ROOT is
#                      set.
#   PUBLISH_TOKEN_CMD  Command printing ONLY a GitHub token with push access
#                      to the publish repo, on stdout. It is read by the
#                      runner on the HOST and passed to git/gh through the
#                      environment: never into argv, never into a VM.
#
# Only on a server with accounts (OMNIGENT_AUTH_ENABLED=1). Leave both
# unset for a server without accounts, which needs neither:
#
#   OMNI_LOGIN_HOME    The HOME `omnigent login` ran with for the runner's
#                      dedicated non-admin account, as the runner's OS
#                      user: the runner signs in from the login stored in
#                      its .omnigent folder. A folder of its own, never the
#                      OS user's real home, which may hold the server's
#                      config: the login writes a server default there.
#   OMNI_SHARE_WITH    Omnigent username of the person watching the run.
#                      Every session is shared with them, so it shows in
#                      their web UI; planners with edit access, to answer.
#                      Needs OMNI_LOGIN_HOME.
#
# Optional:
#
#   OMNI_SBX_SERVICE   The sbx service's socket, for a runner that does not
#                      run as the server's user (see "The sbx service" in
#                      docs/CLOUD.md). Unset, the runner runs sbx itself.
#   OMNI_SBX_RUN_ROOT  For a runner per project: the project's own folder,
#                      which holds its runs, mirrors and records (see
#                      "A runner per project" in docs/CLOUD.md).
#
#   OMNI_PLAN_APPROVAL How the plan is approved: session, digest or
#                      github. Unset, a human types APPROVED in the
#                      planner session.
#   OMNI_PLAN_APPROVER With OMNI_PLAN_APPROVAL=github, and only then: the
#                      numeric GitHub user id whose review of the plan's
#                      pull request starts the build (see "Approval on
#                      GitHub" in docs/PIPELINES.md). The runner refuses
#                      one without the other.
#
#   OMNI_SBX_DISK_METRICS=1
#                      Record what each module costs on disk (every node
#                      worktree and the sbx store, sampled at each stage
#                      boundary) into
#                      <canonical-root>/_metrics/<pipeline>/<run>.jsonl.
#
# OMNI_PIPELINE, OMNI_LAUNCHER_PY, OMNI_LOGIN_HOME and the roots must
# be ABSOLUTE paths, so nothing depends on the directory the script is
# started from. Keep the variables in one file the runner's OS user reads,
# such as an EnvironmentFile for a systemd unit, so every run sees the same
# settings.
#
# Example (adapt to whatever secret store you use: the runner only cares
# that the command prints a token):
#
#   export OMNI_PIPELINE="/path/to/repos/<repo>/omnigent/pipeline.live.yaml"
#   # or, from GitHub: export OMNI_PIPELINE_IN_REPO="omnigent/pipeline.yaml"
#   export OMNI_PUBLISH_REPO="https://github.com/<org>/<repo>"
#   export OMNI_LAUNCHER_PY="/path/to/sbx-omnigent-launcher/.venv/bin/python"
#   export OMNI_SERVER="http://127.0.0.1:6767"
#   export OMNI_LOGIN_HOME="/path/to/runner-login"    # accounts only
#   export OMNI_SHARE_WITH="<username>"               # accounts only
#   export OMNI_CANONICAL_ROOT="/path/to/sbx-canonical"
#   export OMNI_WORKTREE_ROOT="/path/to/sbx-worktrees"
#   export PUBLISH_TOKEN_CMD='pass show <store>/publish-token'
#
# The runner splits PUBLISH_TOKEN_CMD with shlex and runs it as ARGV, never
# through a shell, so nothing in it is expanded, globbed or piped at read
# time. Write absolute paths in it; a '$HOME/...' reaches the command
# verbatim and fails.
#
# This command must READ THE STORE, not a snapshot of it. It is re-run at
# PUSH time, hours after the run began, precisely so a secret rotated
# mid-run is picked up, and re-run once more if the push is rejected as
# unauthenticated. Point it at a file you copied the token into and you
# defeat all of that: the copy goes stale the moment you rotate, and the
# retry re-reads the same stale value. Keep one source of truth.
#
# It must ALSO answer without an interactive prompt, or an unattended
# publish blocks on a prompt nobody is there to answer. Make that one
# secret readable by the runner's OS user without a prompt, and keep it
# encrypted at rest.
#
# ARGUMENTS. Only --run-id, --resume and --keep are accepted; anything
# else is refused. Every other runner setting comes from the environment
# above, and a caller must not be able to override it: the runner takes
# the LAST of a repeated flag, so a passed-through `--server`, `-c` or
# `--publish-token-command` would replace what the environment set, a
# `--plan-approval session` would let whoever can type in the planner
# session approve the plan, and `--no-interactive-plan` would skip the
# approval altogether. For anything else, run `python -m
# sbx_omnigent.runner` directly.
#
# Each pipeline's `repo:` is either its https://github.com/ URL or a
# NEUTRAL local path (for example /path/to/repos/<repo>), so the pipeline
# definition carries no personal filesystem layout. With
# OMNI_PIPELINE_IN_REPO it must be the URL of OMNI_PUBLISH_REPO. A GitHub
# `repo:` is cloned and fetched with PUBLISH_TOKEN_CMD's token, with the
# host's git credential helpers cleared, so the run reads the code as its
# own identity and builds on what GitHub holds. A local path needs no
# credential, and the run builds on whatever that checkout holds. Create
# the path once per machine and repo:
#
#   sudo mkdir -p /path/to/repos
#   sudo ln -s /absolute/path/to/your/<repo>-checkout /path/to/repos/<repo>
#
# NETWORK. List the hosts a pipeline's VMs fetch from under `egress:` in
# its pipeline definition. Before any turn, the runner checks each one
# against what the VMs may reach, so a missing host fails the run at the
# start rather than hours in. Allow a refused host in the server config's
# sandbox.sbx.egress_allow and restart the server: that list is applied to
# each of the launcher's VMs only. Avoid `sbx policy allow network`, which
# opens the host to every sandbox on the machine. See "Declared egress" in
# docs/PIPELINES.md.
#
# A host-level outbound firewall applies on top and is per PROCESS: the
# guests' traffic leaves through the sbx proxy, not your shell, so allow
# that process, permanently. A grant that expires mid-run leaves an
# unattended writer retrying a registry it can no longer reach.
#
# UPDATING. This script is part of the launcher checkout that
# OMNI_LAUNCHER_PY's venv runs. Update both together by updating that
# checkout; never edit an installed copy, or the script and the runner it
# starts drift apart.

set -eu

: "${OMNI_PUBLISH_REPO:?set OMNI_PUBLISH_REPO to the https://github.com/ URL of the publish repo}"
: "${OMNI_LAUNCHER_PY:?set OMNI_LAUNCHER_PY to the launcher venv python}"
: "${OMNI_SERVER:?set OMNI_SERVER to the Omnigent server URL}"
: "${OMNI_WORKTREE_ROOT:?set OMNI_WORKTREE_ROOT to the worktree root}"
: "${PUBLISH_TOKEN_CMD:?set PUBLISH_TOKEN_CMD to a command printing a push token}"

die() {
  echo "run-runner.sh: $*" >&2
  exit 2
}

require_absolute() {
  case $2 in
    /*) ;;
    *) die "$1 must be an absolute path, not '$2'" ;;
  esac
}

# The pipeline is a file on this host or a path in the publish repo, never
# both: the runner would take one and leave the other unread.
if [ -n "${OMNI_PIPELINE:-}" ]; then
  [ -z "${OMNI_PIPELINE_IN_REPO:-}" ] ||
    die 'set OMNI_PIPELINE or OMNI_PIPELINE_IN_REPO, not both'
  require_absolute OMNI_PIPELINE "$OMNI_PIPELINE"
elif [ -z "${OMNI_PIPELINE_IN_REPO:-}" ]; then
  die 'set OMNI_PIPELINE to the pipeline definition, or OMNI_PIPELINE_IN_REPO to its path in the publish repo'
fi
require_absolute OMNI_LAUNCHER_PY "$OMNI_LAUNCHER_PY"
require_absolute OMNI_WORKTREE_ROOT "$OMNI_WORKTREE_ROOT"

# A run root holds the mirrors unless OMNI_CANONICAL_ROOT names a folder
# inside it, so only without one is OMNI_CANONICAL_ROOT required.
if [ -n "${OMNI_SBX_RUN_ROOT:-}" ]; then
  require_absolute OMNI_SBX_RUN_ROOT "$OMNI_SBX_RUN_ROOT"
elif [ -z "${OMNI_CANONICAL_ROOT:-}" ]; then
  die 'set OMNI_CANONICAL_ROOT to the canonical mirror root, or OMNI_SBX_RUN_ROOT to a run root of the project'"'"'s own'
fi

case $OMNI_SERVER in
  http://* | https://*) ;;
  *) die "OMNI_SERVER must be an http:// or https:// URL, not '$OMNI_SERVER'" ;;
esac

# The push authenticates with PUBLISH_TOKEN_CMD's GitHub token, which only
# applies over https. An ssh URL would push with whatever key the host
# offers instead, the same broad-credential problem described above.
case $OMNI_PUBLISH_REPO in
  https://github.com/*) ;;
  *) die "OMNI_PUBLISH_REPO must be an https://github.com/ URL, not '$OMNI_PUBLISH_REPO'" ;;
esac

# The campaign id is REQUIRED and this file carries no default: a default
# went stale with every module, and keeping it current cost a pull request
# per campaign.
#
#   run-runner.sh --run-id <campaign>-1             clean start
#   run-runner.sh --run-id <campaign>-1 --resume    continue that one
#
# The id names the run's folder,
# $OMNI_WORKTREE_ROOT/runs/<pipeline>/<run-id>/, and it is what --resume
# keys on, so a wrong one either resumes a finished campaign or files this
# one's work under a previous campaign's name. It also names every branch
# the run publishes (pipeline/<run-id>-<module>), so reusing a finished
# campaign's id recreates branch names already merged and deleted on the
# remote. Each pipeline has its own folder, so an id needs to be unique
# only among that pipeline's runs.
#
# The convention is <campaign>-<attempt>. The attempt number rises only when
# a campaign is restarted from scratch rather than resumed. A campaign of
# several modules runs as ONE campaign, not one per module: campaign mode
# threads each module's winning branch into the next within a single run.
#
# Because the id becomes a folder name, it must be letters, digits, '.',
# '_' and '-', and must not begin with '.' or '-'.
run_id=
have_run_id=false
resume=false
keep=false
while [ $# -gt 0 ]; do
  case $1 in
    --run-id | --run-id=*)
      [ "$have_run_id" = false ] || die 'pass --run-id once'
      have_run_id=true
      if [ "$1" = --run-id ]; then
        [ $# -ge 2 ] || die '--run-id needs a value'
        run_id=$2
        shift
      else
        run_id=${1#--run-id=}
      fi
      ;;
    --resume) resume=true ;;
    --keep) keep=true ;;
    *)
      die "refusing '$1': only --run-id, --resume and --keep are accepted; every other setting comes from the environment"
      ;;
  esac
  shift
done
case $run_id in
  '' | [.-]* | *[!A-Za-z0-9._-]*)
    die 'pass a campaign id, e.g. --run-id <campaign>-<attempt>'
    ;;
esac

set -- --run-id "$run_id"
if [ "$resume" = true ]; then
  set -- "$@" --resume
fi
if [ "$keep" = true ]; then
  set -- "$@" --keep
fi

# How the plan is approved, when the environment says. Whether a mode
# and an approver go together is the runner's check, made before any VM.
if [ -n "${OMNI_PLAN_APPROVER:-}" ]; then
  set -- --plan-approver "$OMNI_PLAN_APPROVER" "$@"
fi
if [ -n "${OMNI_PLAN_APPROVAL:-}" ]; then
  set -- --plan-approval "$OMNI_PLAN_APPROVAL" "$@"
fi

# A server with accounts: sign in from the runner account's login, and
# share each session with the person watching. A server without accounts
# needs neither, so each is passed only when set.
if [ -n "${OMNI_SHARE_WITH:-}" ]; then
  set -- --share-with "$OMNI_SHARE_WITH" "$@"
fi
if [ -n "${OMNI_LOGIN_HOME:-}" ]; then
  require_absolute OMNI_LOGIN_HOME "$OMNI_LOGIN_HOME"
  set -- --login-home "$OMNI_LOGIN_HOME" "$@"
fi

# A run root of the project's own, and the mirrors wherever they are set
# to go: inside the run root when OMNI_CANONICAL_ROOT is unset.
if [ -n "${OMNI_SBX_RUN_ROOT:-}" ]; then
  set -- --run-root "$OMNI_SBX_RUN_ROOT" "$@"
fi
if [ -n "${OMNI_CANONICAL_ROOT:-}" ]; then
  require_absolute OMNI_CANONICAL_ROOT "$OMNI_CANONICAL_ROOT"
  set -- --canonical-root "$OMNI_CANONICAL_ROOT" "$@"
fi

if [ -n "${OMNI_PIPELINE_IN_REPO:-}" ]; then
  set -- --pipeline-in-repo "$OMNI_PIPELINE_IN_REPO" "$@"
else
  set -- -c "$OMNI_PIPELINE" "$@"
fi

exec "$OMNI_LAUNCHER_PY" -m sbx_omnigent.runner \
  --server "$OMNI_SERVER" \
  --worktree-root "$OMNI_WORKTREE_ROOT" \
  --publish-repo "$OMNI_PUBLISH_REPO" \
  --publish-token-command "$PUBLISH_TOKEN_CMD" \
  "$@"
