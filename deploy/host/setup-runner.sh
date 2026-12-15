#!/bin/bash
# Give one project's pipeline runner an OS user of its own.
#
#   setup-runner.sh <project> <run-root> <worktree-root> <server-user>
#
# Optional: a host where the server and every runner run as one user
# needs none of this (see "One user or a user per project" in the
# README, and "A runner per project" in docs/CLOUD.md).
#
# Run as root, once per project, while none of the project's runs is
# going. Safe to run again. <run-root> is the project's own folder;
# <worktree-root> is the server's sandbox.sbx.worktree_root, which the
# server has already published its VM budget in (start it once first);
# <server-user> is the OS user the server and the sbx service run as.
# It makes:
#
#   group omni-runners   the server's user and every runner's user:
#                        they read the VM budget, and may connect to
#                        the sbx service's socket
#   user run-<project>   system account, home /var/lib/run-<project>
#                        (0700), password locked, no login shell, no
#                        sudo, and not in kvm: it never runs sbx
#   <worktree-root>/.sbx-omnigent-vms/<uid>
#                        the runner's budget records (2750)
#   <run-root>           the runner's, with read, write and passage for
#                        the server's user, whose VMs write the
#                        worktrees in it; a default ACL gives both
#                        access to what either makes in it. sbx writes
#                        what a VM changes without that ACL, so the sbx
#                        service shares those files back to the runner
#   /var/lib/run-<project>/omnigent-login
#                        the HOME `omnigent login` runs with (0700)
#
# and gives run-<project> passage (no read) through <worktree-root>,
# by ACL, to reach the budget. It prints the lines to add to the sbx
# service's config and the server's, and what is left to do by hand.
#
# The runner has one name everywhere: run-<project> is its OS user,
# its Omnigent account and the name of its publish token on GitHub, so
# no step names it differently.
set -euo pipefail

#: The group every runner's user and the server's user share.
readonly GROUP=omni-runners
#: Folder names the launcher uses under the worktree root.
readonly BUDGET_DIR=.sbx-omnigent-vms
#: Groups a runner must never be in: each would give it sbx, root, or
#: the server's files.
readonly FORBIDDEN_GROUPS='kvm sudo admin adm wheel docker'

die() {
  echo "setup-runner.sh: $*" >&2
  exit 2
}

# Whether user $1 may use path $3 as $2 asks (r, w and x combined), as
# the kernel answers it, ACL entries included. Not /usr/bin/test: on
# some systems (Rust coreutils) its -r, -w and -x read only the mode
# bits, and say no to access an ACL entry grants.
can() {
  runuser -u "$1" -- /usr/bin/python3 -I -c \
    'import os, sys
modes = {"r": os.R_OK, "w": os.W_OK, "x": os.X_OK}
sys.exit(not os.access(sys.argv[2], sum(modes[m] for m in sys.argv[1])))' \
    "$2" "$3"
}

# The path itself, with no link, '..', '.' or doubled '/' in it: every
# check below then holds for the folder the runner and server use.
require_real() {
  case $2 in
    /*) ;;
    *) die "$1 must be an absolute path, not '$2'" ;;
  esac
  [ "$(realpath -m -- "$2")" = "$2" ] \
    || die "$1 must be written as its real path, with no link in it: '$2'"
}

# Whether $1 is $2 or lies under it.
within() {
  [ "$1" = "$2" ] || [[ $1 == "${2%/}/"* ]]
}

# The mode bits of a path, in octal, as stat prints them (e.g. 1777).
mode_of() {
  stat -c '%a' -- "$1"
}

# Whether the group or others may write a folder (mode in octal).
open_to_others() {
  (( (8#$1 & 8#022) != 0 ))
}

# Every folder above the run root must belong to root or the server's
# user, and be writable by no one else unless sticky (as /tmp is):
# otherwise someone could rename the run root away and put their own in
# its place. The runner refuses such a run root too.
check_parents() {
  local path=$1 owner mode
  while [ "$path" != / ]; do
    path=$(dirname -- "$path")
    [ -d "$path" ] && [ ! -L "$path" ] || die "$path is not a folder"
    owner=$(stat -c '%u' -- "$path")
    mode=$(mode_of "$path")
    if [ "$owner" -ne 0 ] && [ "$owner" -ne "$server_uid" ]; then
      die "$path, above the run root, belongs to uid $owner: only root or $server_user may own it"
    fi
    if open_to_others "$mode" && (( (8#$mode & 8#1000) == 0 )); then
      die "$path, above the run root, may be written by others and is not sticky"
    fi
  done
}

if [ $# -ne 4 ]; then
  die 'usage: setup-runner.sh <project> <run-root> <worktree-root> <server-user>'
fi
project=$1
run_root=$2
worktree_root=$3
server_user=$4

# The sbx service's rule for a project (VM names carry it), kept short
# enough that run-<project> is a valid user name (32 characters).
[[ $project =~ ^[a-z0-9]([a-z0-9-]{0,26}[a-z0-9])?$ ]] \
  || die "project must be 1-28 lower-case letters, digits and inner '-', not '$project'"
require_real run-root "$run_root"
require_real worktree-root "$worktree_root"
if within "$worktree_root" "$run_root"; then
  die "the run root $run_root holds the worktree root, and with it every project's work"
fi
within "$run_root" "$worktree_root/$BUDGET_DIR" \
  && die 'the run root cannot be inside the VM budget'

[ "$(id -u)" -eq 0 ] || die 'run as root'
command -v setfacl >/dev/null || die 'install the acl package first'
[ -x /usr/bin/python3 ] || die 'install python3 first'
id -u "$server_user" >/dev/null 2>&1 || die "no user '$server_user'"
server_uid=$(id -u "$server_user")
[ "$server_uid" -ne 0 ] || die 'the server must not run as root'

runner="run-$project"
home="/var/lib/$runner"
budget="$worktree_root/$BUDGET_DIR"

# The budget is trusted by a runner only when the server's user owns
# the worktree root and no one else may write it.
[ -d "$worktree_root" ] && [ ! -L "$worktree_root" ] \
  || die "$worktree_root is not a folder"
[ "$(stat -c '%u' -- "$worktree_root")" -eq "$server_uid" ] \
  || die "$worktree_root must belong to $server_user"
open_to_others "$(mode_of "$worktree_root")" \
  && die "$worktree_root must be writable by $server_user only"
[ -d "$budget" ] && [ ! -L "$budget" ] \
  || die "$budget does not exist: start the server once, so it publishes the VM budget"
[ "$(stat -c '%u' -- "$budget")" -eq "$server_uid" ] \
  || die "$budget must belong to $server_user"

check_parents "$run_root"
if [ -e "$run_root" ] || [ -L "$run_root" ]; then
  [ -d "$run_root" ] && [ ! -L "$run_root" ] \
    || die "$run_root exists and is not a folder"
  id -u "$runner" >/dev/null 2>&1 \
    && [ "$(stat -c '%u' -- "$run_root")" -eq "$(id -u "$runner")" ] \
    || die "$run_root exists and does not belong to $runner"
fi

getent group "$GROUP" >/dev/null || groupadd --system "$GROUP"
if ! id -u "$runner" >/dev/null 2>&1; then
  useradd --system --user-group --create-home --home-dir "$home" \
    --shell /usr/sbin/nologin --comment "Pipeline runner of $project" \
    "$runner"
fi
[ "$(getent passwd "$runner" | cut -d: -f6)" = "$home" ] \
  || die "$runner exists with another home"
usermod --lock "$runner"
chmod 0700 "$home"
usermod --append --groups "$GROUP" "$runner"
usermod --append --groups "$GROUP" "$server_user"
server_group=$(id -gn "$server_user")
for group in $(id -Gn "$runner"); do
  for forbidden in $FORBIDDEN_GROUPS "$server_group"; do
    [ "$group" != "$forbidden" ] \
      || die "$runner is in group $group: remove it (gpasswd -d $runner $group)"
  done
done
runner_uid=$(id -u "$runner")

# The budget's records are read through its group; a set-group-ID bit
# on each folder gives every record written later the same group.
chgrp -R -P "$GROUP" "$budget"
find "$budget" -type d -exec chmod g+s {} +
install -d -o "$runner" -g "$GROUP" -m 2750 "$budget/$runner_uid"
setfacl -m "u:$runner:x" "$worktree_root"

install -d -o "$runner" -g "$runner" -m 0750 "$run_root"
chmod o-rwx "$run_root"
setfacl -m "u:$server_user:rwx,d:u:$server_user:rwx,d:u:$runner:rwx,m::rwx,d:m::rwx,d:g::---,d:o::---" \
  "$run_root"
install -d -o "$runner" -g "$runner" -m 0700 "$home/omnigent-login"

# Proof, as each user, that it reaches what it needs.
can "$runner" rx "$budget/$runner_uid" \
  || die "$runner cannot reach $budget: a folder above it keeps it out"
can "$runner" wx "$run_root" \
  || die "$runner cannot write $run_root"
can "$server_user" wx "$run_root" \
  || die "$server_user cannot reach $run_root: a folder above it keeps it out"

cat <<EOF
done: $runner (uid $runner_uid) owns $run_root.

Left to do, in order:

1. Add the runner to the sbx service's config (its runners: list):

     - user: $runner
       project: $project
       run_root: $run_root

2. Add the runner's account to the server's config, under
   sandbox.sbx.run_roots:

     $runner: $run_root

3. Restart the server and the sbx service: $server_user joined
   $GROUP, which a running process does not see.

4. Invite the Omnigent account $runner, the OS user's own name (admin
   off), register it, and sign it in as the runner:

     runuser -u $runner -- env HOME=$home/omnigent-login /path/to/venv/bin/omnigent login <server-url>

5. Give $runner read access to the project's checkout (the pipeline's
   repo:), its publish token, and its environment file. Name the token
   $runner on GitHub too.
EOF
