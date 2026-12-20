#!/bin/bash
# Let one project's agents start fresh runs of its pipeline.
#
#   setup-campaign.sh <project> <launcher>
#
# Run as root, once per project, after setup-runner.sh made
# run-<project>, setup-agent-account.sh made agent-<project>, and you
# wrote /etc/omni-campaign/<project>.env (see "Runs an agent starts" in
# docs/CLOUD.md). Safe to run again, and again after updating the
# launcher. <launcher> is the deployed launcher checkout whose venv the
# runner runs. It installs, from that checkout:
#
#   /etc/systemd/system/omni-<project>-campaign@.service
#                        one run per instance, as run-<project>, with
#                        the settings of the env file
#   /etc/polkit-1/rules.d/05-omni-<project>-campaign.rules
#                        agent-<project> may start that unit and do
#                        nothing else with it, or with any other unit
#
# in that order, and reloads systemd; polkit reads the rule at once.
# The rule is written only once systemd sees the unit's template: its
# yes would otherwise also let the agent start a transient unit of
# that name as root (see the rule's comment). For the same reason,
# remove the rule first when undoing it.
#
# The run executes the checkout's code with the project's publish
# token, and the env file decides what it runs, so it refuses a
# checkout, or a folder above it, that anyone but root may change, and
# an env file anyone but root may read or change.
set -euo pipefail

readonly ENV_DIR=/etc/omni-campaign
readonly UNIT_DIR=/etc/systemd/system
readonly RULES_DIR=/etc/polkit-1/rules.d

die() {
  echo "setup-campaign.sh: $*" >&2
  exit 2
}

# The mode bits of a path, in octal, as stat prints them (e.g. 755).
mode_of() {
  stat -c '%a' -- "$1"
}

# Refuse $1 unless root owns it and no one else may write it.
require_root_only() {
  [ "$(stat -c '%u' -- "$1")" -eq 0 ] || die "$1 must belong to root"
  (( (8#$(mode_of "$1") & 8#022) == 0 )) \
    || die "$1 must be writable by root only"
}

# Refuse every folder above $1 that someone but root could change:
# they could swap the checkout for one of their own.
check_parents() {
  local path=$1
  while [ "$path" != / ]; do
    path=$(dirname -- "$path")
    require_root_only "$path"
  done
}

# Write $1 with PROJECT and the launcher put in, as $2, in one step.
install_template() {
  local staged
  staged=$(mktemp "$2.XXXXXX")
  sed -e "s/PROJECT/$project/g" -e "s#/path/to/launcher#$launcher#g" \
    -- "$1" > "$staged"
  chmod 0644 "$staged"
  mv -f -- "$staged" "$2"
}

if [ $# -ne 2 ]; then
  die 'usage: setup-campaign.sh <project> <launcher>'
fi
project=$1
launcher=$2

# setup-runner.sh's rule for a project, so run-<project> exists.
[[ $project =~ ^[a-z0-9]([a-z0-9-]{0,26}[a-z0-9])?$ ]] \
  || die "project must be 1-28 lower-case letters, digits and inner '-', not '$project'"
# Written into the unit as it is, so only characters that need no
# quoting there or in sed.
[[ $launcher =~ ^/[A-Za-z0-9._/-]+$ ]] \
  || die "launcher must be an absolute path of letters, digits, '.', '_', '-' and '/', not '$launcher'"
[ "$(realpath -m -- "$launcher")" = "$launcher" ] \
  || die "launcher must be written as its real path, with no link in it: '$launcher'"

[ "$(id -u)" -eq 0 ] || die 'run as root'
runner="run-$project"
agent="agent-$project"
id -u "$runner" >/dev/null 2>&1 || die "no user $runner: run setup-runner.sh first"
id -u "$agent" >/dev/null 2>&1 || die "no user $agent: run setup-agent-account.sh first"
[ -d "$RULES_DIR" ] || die "no $RULES_DIR: install polkitd first"

[ -d "$launcher" ] || die "$launcher is not a folder"
for part in deploy/host/start-campaign.sh scripts/run-runner.sh \
  deploy/host/omni-PROJECT-campaign@.service \
  deploy/host/omni-PROJECT-campaign.rules; do
  [ -f "$launcher/$part" ] || die "$launcher has no $part: is it the launcher?"
done
check_parents "$launcher"
changeable=$(find "$launcher" \( ! -user root -o -perm /022 \) -print -quit)
[ -z "$changeable" ] \
  || die "$changeable, in the launcher, belongs to someone but root or may be written by others"

env_file="$ENV_DIR/$project.env"
[ -d "$ENV_DIR" ] && [ ! -L "$ENV_DIR" ] \
  || die "write $env_file first (see \"Runs an agent starts\" in docs/CLOUD.md)"
require_root_only "$ENV_DIR"
check_parents "$ENV_DIR"
[ -f "$env_file" ] && [ ! -L "$env_file" ] \
  || die "write $env_file first (see \"Runs an agent starts\" in docs/CLOUD.md)"
[ "$(stat -c '%u' -- "$env_file")" -eq 0 ] \
  || die "$env_file must belong to root"
(( (8#$(mode_of "$env_file") & 8#077) == 0 )) \
  || die "$env_file must be for root only (chmod 0600): systemd reads it before the run starts"

unit="omni-$project-campaign@.service"
rule="05-omni-$project-campaign.rules"
# Its name before it had to run ahead of a project's own rules, and
# before it checked for the template: never left beside the new one.
old_rule="60-omni-$project-campaign.rules"
install_template "$launcher/deploy/host/omni-PROJECT-campaign@.service" \
  "$UNIT_DIR/$unit"
systemctl daemon-reload
# A yes for a name no unit file provides would let the agent start a
# transient unit of that name, so the rule waits until systemd sees
# the template, and goes if systemd does not.
probe="omni-$project-campaign@setup-probe.service"
fragment=$(systemctl show -P FragmentPath -- "$probe")
if [ "$fragment" != "$UNIT_DIR/$unit" ]; then
  rm -f -- "$RULES_DIR/$rule" "$RULES_DIR/$old_rule"
  die "systemd reads $probe from '$fragment', not $UNIT_DIR/$unit: the rule is not installed, and any earlier copy is removed"
fi
install_template "$launcher/deploy/host/omni-PROJECT-campaign.rules" \
  "$RULES_DIR/$rule"
rm -f -- "$RULES_DIR/$old_rule"

cat <<EOF
done: $agent may start $unit instances, one run each.

Check it as the agent, with a run id no run has used:

  runuser -u $agent -- systemctl start omni-$project-campaign@<run-id>.service
  journalctl -u omni-$project-campaign@<run-id>.service

and that each of these is refused:

  runuser -u $agent -- systemctl stop omni-$project-campaign@<run-id>.service
  runuser -u $agent -- systemctl set-environment X=1
  runuser -u $agent -- systemd-run --unit=omni-$project-campaign@probe.service /bin/true

The last must say the unit "was already loaded or has a fragment file".

To undo it, the rule first, so no yes outlives the unit:

  rm -f $RULES_DIR/$rule
  rm -f $UNIT_DIR/$unit
  systemctl daemon-reload
EOF
