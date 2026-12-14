#!/bin/sh
# Check systemd unit files with `systemd-analyze verify`, as pre-commit
# runs it on deploy/**/*.service and *.socket:
#
#   check-units.sh <unit-file>...
#
# verify reports most mistakes (an unknown key, a misspelt section) as
# a warning and still succeeds, so this fails on ANY line it prints
# about the files given. One complaint is allowed: a program that is
# not installed, when it is under /usr/local/bin, where a unit's
# program is linked when the host is set up, or under /path/to/, the
# placeholder a unit's install replaces. Neither exists where this
# check runs.
# Lines about the host's own units (absolute paths under /usr/lib,
# /lib, /etc or /run) are left out: they are not this repository's.
set -eu

[ $# -gt 0 ] || exit 0
command -v systemd-analyze >/dev/null || {
  echo 'check-units.sh: systemd-analyze is not installed here' >&2
  exit 1
}

status=0
output=$(systemd-analyze verify --man=no "$@" 2>&1) || status=$?

missing_program=': Command \(/usr/local/bin/[A-Za-z0-9._-]*\|/path/to/[A-Za-z0-9._/-]*\) is not executable: No such file or directory$'
host_unit='^/\(usr/lib\|lib\|etc\|run\)/'
found=$(printf '%s\n' "$output" | grep -v -e "$missing_program" -e "$host_unit" | grep -v '^$' || true)

if [ -n "$found" ]; then
  printf '%s\n' "$found" >&2
  exit 1
fi
if [ "$status" -ne 0 ] && ! printf '%s\n' "$output" | grep -q -e "$missing_program"; then
  echo "systemd-analyze verify failed with status $status" >&2
  exit 1
fi
