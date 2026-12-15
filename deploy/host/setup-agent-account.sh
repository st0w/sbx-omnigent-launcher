#!/bin/bash
# Give one project's interactive agents an OS account of their own.
#
#   setup-agent-account.sh <project> <checkout> <human> [<reader>]
#
# Optional: see docs/IDENTITIES.md for both ways of running, and why.
#
# Run as root, once per project, while no agent is working in
# <checkout>. Safe to run again. It creates:
#
#   user  agent-<project>  system account, home /var/lib/agent-<project>
#                          (0700), password locked, no sudo
#   group dev-<project>    agent-<project> and <human>, who read and
#                          write <checkout>
#   /var/lib/agent-handoff/<project>
#                          files the agent hands to <human> (commit
#                          messages, PR bodies): the agent writes, the
#                          group reads (2750)
#
# and hands <checkout> to them: owner agent-<project>, group
# dev-<project>, nothing for anyone else. Name a <reader> only when
# another account must read the checkout: the user the project's
# pipeline runner runs as, which clones the checkout into its mirror
# (run-<project> for a runner of its own; see setup-runner.sh), or the
# server's user when every runner runs as it. A project with no
# pipeline names none. drop-checkout-reader.sh takes a reader off.
#
# A default ACL keeps files created later group-writable whatever the
# creator's umask, and keeps the reader's read on them.
set -euo pipefail

die() {
  echo "setup-agent-account.sh: $*" >&2
  exit 2
}

if [ $# -lt 3 ] || [ $# -gt 4 ]; then
  die 'usage: setup-agent-account.sh <project> <checkout> <human> [<reader>]'
fi
project=$1
checkout=$2
human=$3
reader=${4:-}

[[ $project =~ ^[a-z][a-z0-9-]{0,23}$ ]] \
  || die "project must be lower-case letters, digits and '-', not '$project'"
case $checkout in
  /*) ;;
  *) die "checkout must be an absolute path, not '$checkout'" ;;
esac
# Its real path, with no link in it: ownership is handed over below,
# and a link would hand over wherever it led.
[ "$(realpath -m -- "$checkout")" = "$checkout" ] \
  || die "checkout must be written as its real path, with no link in it: '$checkout'"
[ "$checkout" != / ] || die 'the checkout cannot be /'
[ -d "$checkout" ] || die "$checkout is not a directory"
[ -d "$checkout/.git" ] || die "$checkout is not a git checkout"

[ "$(id -u)" -eq 0 ] || die 'run as root'
id -u "$human" >/dev/null 2>&1 || die "no user '$human'"
[ "$(id -u "$human")" -ne 0 ] || die 'the human must not be root'
if [ -n "$reader" ]; then
  id -u "$reader" >/dev/null 2>&1 || die "no user '$reader'"
  [ "$(id -u "$reader")" -ne 0 ] || die 'the reader must not be root'
fi
command -v setfacl >/dev/null || die 'install the acl package first'

agent="agent-$project"
group="dev-$project"
home="/var/lib/$agent"

# Everyone but these loses access below, so refuse while a unit names
# the checkout or another user's process works in it: it would fail at
# its next start (see check-path-unused.sh).
keep=(--except "$human")
[ -z "$reader" ] || keep+=(--except "$reader")
! id -u -- "$agent" >/dev/null 2>&1 || keep+=(--except "$agent")
here=$(dirname -- "$(realpath -- "$0")")
"$here/check-path-unused.sh" "${keep[@]}" "$checkout" \
  || die 'nothing was changed'

getent group "$group" >/dev/null || groupadd --system "$group"
if ! id -u "$agent" >/dev/null 2>&1; then
  useradd --system --user-group --create-home --home-dir "$home" \
    --shell /bin/bash --comment "Omnigent agents of $project" "$agent"
fi
[ "$(getent passwd "$agent" | cut -d: -f6)" = "$home" ] \
  || die "$agent exists with another home"
usermod --lock "$agent"
chmod 0700 "$home"
usermod --append --groups "$group" "$agent"
usermod --append --groups "$group" "$human"

# -P: never follow a link out of the checkout.
chown -R -h -P "$agent:$group" "$checkout"
chmod -R g=u,o= "$checkout"
find "$checkout" -type d -exec chmod g+s {} +
default_acl='d:u::rwx,d:g::rwx,d:o::---'
if [ -n "$reader" ]; then
  setfacl -R -P -m "u:$reader:rX" "$checkout"
  default_acl="$default_acl,d:u:$reader:r-x"
fi
find "$checkout" -type d -exec setfacl -m "$default_acl" {} +

# Only root creates entries in the handoff root, so no one can plant a
# link where a project's folder goes.
install -d -o root -g root -m 0711 /var/lib/agent-handoff
install -d -o "$agent" -g "$group" -m 2750 "/var/lib/agent-handoff/$project"

echo "done: $agent owns $checkout; $human joins $group at next login"
