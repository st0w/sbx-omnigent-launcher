#!/bin/sh
# Start one fresh pipeline run that a project's agent asked for.
#
#   start-campaign.sh [--check] <run-id>
#
# omni-PROJECT-campaign@<run-id>.service runs it as run-PROJECT, with
# the settings of /etc/omni-campaign/PROJECT.env (see "Runs an agent
# starts" in docs/CLOUD.md), and it hands them to scripts/run-runner.sh
# with the run id alone. The agent chooses only the run id, so these
# hold whatever else is in that file:
#
#   - The pipeline and the code it builds on come from the publish
#     repo's default branch on GitHub (OMNI_PIPELINE_IN_REPO), never a
#     file on this host, which an agent might change.
#   - The plan is approved by a review on GitHub, by the approver the
#     file names (OMNI_PLAN_APPROVAL=github, OMNI_PLAN_APPROVER). In the
#     planner session an agent could type APPROVED itself.
#   - The run has a folder of the project's own (OMNI_SBX_RUN_ROOT).
#   - The run is a fresh one: an id any of the project's pipelines has
#     run under, going or finished, is refused. Resuming a run, or
#     starting it again from scratch, is the human's.
#
# With --check it makes the same checks and starts nothing. The unit
# runs that first, as ExecStartPre=, so a refusal fails the agent's
# `systemctl start` itself: the agent cannot read the journal.
set -eu

die() {
  echo "start-campaign.sh: $*" >&2
  exit 2
}

check_only=false
if [ $# -eq 2 ] && [ "$1" = --check ]; then
  check_only=true
  shift
fi
[ $# -eq 1 ] || die 'usage: start-campaign.sh [--check] <run-id>'
run_id=$1

# The runner's rule for a run id, which names a folder. polkit holds
# the instance to the same rule; checked again here, since the id is
# used in a path below.
case $run_id in
  '' | [.-]* | *[!A-Za-z0-9._-]*)
    die "'$run_id' is not a run id: letters, digits, '.', '_' and '-', not starting with '.' or '-'"
    ;;
esac
[ "${#run_id}" -le 64 ] || die 'a run id is at most 64 characters'
# The runner refuses these too, but only once the run has started, so
# the agent would not see it.
case $run_id in
  *.status.json | *.approval.json | *.plan.md)
    die "'$run_id' is not a run id: it ends as a record kept beside a run does"
    ;;
esac

[ -z "${OMNI_PIPELINE:-}" ] \
  || die 'a run an agent starts reads its pipeline from GitHub: set OMNI_PIPELINE_IN_REPO, not OMNI_PIPELINE'
[ -n "${OMNI_PIPELINE_IN_REPO:-}" ] \
  || die "set OMNI_PIPELINE_IN_REPO to the pipeline's path in the publish repo"
[ "${OMNI_PLAN_APPROVAL:-}" = github ] \
  || die "a run an agent starts is approved on GitHub: set OMNI_PLAN_APPROVAL=github, not '${OMNI_PLAN_APPROVAL:-}'"
case ${OMNI_PLAN_APPROVER:-} in
  '' | *[!0-9]*)
    die "set OMNI_PLAN_APPROVER to the approver's numeric GitHub user id"
    ;;
esac
case ${OMNI_SBX_RUN_ROOT:-} in
  /*) ;;
  *) die "set OMNI_SBX_RUN_ROOT to the project's run root, an absolute path" ;;
esac

# A run's folder is runs/<pipeline>/<run-id>, and the pipeline's name
# is known only once the runner reads it, so look under every pipeline.
# A run that finished cleanly has no folder left, only the records the
# runner keeps beside it (RECORD_SUFFIXES in
# sbx_omnigent/runner/status.py), so those mark a run too.
runs=$OMNI_SBX_RUN_ROOT/runs
for found in "$runs"/*/"$run_id" "$runs"/*/"$run_id".status.json \
  "$runs"/*/"$run_id".approval.json "$runs"/*/"$run_id".plan.md; do
  if [ -e "$found" ] || [ -L "$found" ]; then
    die "run $run_id was started already ($found): a run an agent starts is a fresh one, so choose a new id"
  fi
done

[ "$check_only" = false ] || exit 0

here=$(dirname -- "$0")
exec /bin/sh "$here/../../scripts/run-runner.sh" --run-id "$run_id"
