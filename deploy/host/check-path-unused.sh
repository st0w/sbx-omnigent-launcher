#!/bin/bash
# Refuse to take access off a path while something still uses it.
#
#   check-path-unused.sh [--only <user>]... [--except <user>]... <path>
#
# A running process keeps its working folder after it loses access to
# it, so access taken away shows only at the process's next start,
# which can be long after. On 2026-12-14 the server's unit worked in a
# project checkout, its user's access to the checkout was removed, and
# the server failed to start at the next deploy. Run this before
# taking anyone's access off <path>; setup-agent-account.sh and
# drop-checkout-reader.sh run it themselves. It changes nothing. Run it
# as root: anyone else sees only their own processes.
#
# It refuses, naming each, while
#
#   - a systemd unit or drop-in names <path> or a path inside it, in
#     any setting, run as any user. The unit would fail at its next
#     start if its user lost access, and should not run from a checkout
#     an agent writes anyway: the agent could change what it runs.
#   - a process works inside <path> (its working or root folder), run
#     as a user this counts: each --only user, or else everyone but each
#     --except user. Never root, who cannot lose access, nor this
#     script, which works from /.
#
# --unit-dir <folder> (repeatable) searches that folder for units in
# place of systemd's own, for tests.
#
# Exit status: 0 nothing uses it, 1 something does, 2 a usage error.
set -euo pipefail

die() {
  echo "check-path-unused.sh: $*" >&2
  exit 2
}

only=()
except=()
unit_dirs=()
while [ $# -gt 0 ]; do
  case $1 in
    --only | --except | --unit-dir)
      [ $# -ge 2 ] || die "$1 needs a value"
      case $1 in
        --only) only+=("$2") ;;
        --except) except+=("$2") ;;
        *) unit_dirs+=("$2") ;;
      esac
      shift 2
      ;;
    -*) die "no option '$1'" ;;
    *) break ;;
  esac
done
[ $# -eq 1 ] \
  || die 'usage: check-path-unused.sh [--only <user>]... [--except <user>]... <path>'
path=$1

case $path in
  /*) ;;
  *) die "path must be absolute, not '$path'" ;;
esac
# Its real path, with no link in it: processes and units name the real
# one.
[ "$(realpath -m -- "$path")" = "$path" ] \
  || die "path must be written as its real path, with no link in it: '$path'"
[ "$path" != / ] || die 'the path cannot be /'
[ ${#only[@]} -eq 0 ] || [ ${#except[@]} -eq 0 ] \
  || die 'give --only or --except, not both'

# Each counted (or excepted) user's id, between spaces.
only_ids=' '
for user in "${only[@]}"; do
  id=$(id -u -- "$user" 2>/dev/null) || die "no user '$user'"
  only_ids+="$id "
done
except_ids=' '
for user in "${except[@]}"; do
  id=$(id -u -- "$user" 2>/dev/null) || die "no user '$user'"
  except_ids+="$id "
done

counted() {
  [ "$1" -ne 0 ] || return 1
  if [ ${#only[@]} -gt 0 ]; then
    [[ $only_ids == *" $1 "* ]]
  else
    [[ $except_ids != *" $1 "* ]]
  fi
}

# Out of <path>, so this script's own processes are not counted.
cd /

if [ ${#unit_dirs[@]} -eq 0 ]; then
  for dir in /etc/systemd/system /etc/systemd/system.control \
    /run/systemd/system /run/systemd/system.control \
    /run/systemd/transient /usr/local/lib/systemd/system \
    /usr/lib/systemd/system; do
    [ ! -d "$dir" ] || unit_dirs+=("$dir")
  done
fi

# The path as a whole name: not inside a longer name, such as the same
# path with -old after it.
pattern=$(printf '%s' "$path" | sed 's/[][\.*^$+?(){}|]/\\&/g')
pattern="(^|[^[:alnum:]._/])$pattern([^[:alnum:]._-]|\$)"
units=''
if [ ${#unit_dirs[@]} -gt 0 ]; then
  status=0
  units=$(grep -RnIE -- "$pattern" "${unit_dirs[@]}") || status=$?
  [ "$status" -le 1 ] || die 'could not read every unit'
fi

# Every process's working and root folder, in one pass. A process can
# end, or hide its folders from this user, at any moment: then it has
# none to report.
processes=''
while IFS= read -r -d '' link && IFS= read -r -d '' folder; do
  case $folder in
    "$path" | "$path"/*) ;;
    *) continue ;;
  esac
  proc=${link%/*}
  uid=$(awk '/^Uid:/ { print $5 }' "$proc/status" 2>/dev/null) \
    || continue
  counted "$uid" || continue
  user=$(id -nu -- "$uid" 2>/dev/null) || user=$uid
  processes+="  ${proc#/proc/} $user ${link##*/}=$folder"$'\n'
done < <(
  find /proc/[0-9]*/cwd /proc/[0-9]*/root -maxdepth 0 \
    -printf '%p\0%l\0' 2>/dev/null || true
)

[ "$(id -u)" -eq 0 ] \
  || echo "check-path-unused.sh: not root: only this user's processes were seen" >&2

if [ -n "$units" ] || [ -n "$processes" ]; then
  echo "check-path-unused.sh: $path is still in use" >&2
  [ -z "$units" ] || printf 'Units that name it:\n%s\n' "$units" >&2
  [ -z "$processes" ] \
    || printf 'Processes inside it (pid, user, folder):\n%s' "$processes" >&2
  echo 'Move each out of it first; a service never runs from a checkout.' >&2
  exit 1
fi
echo "unused: no unit names $path, and no process counted works in it"
