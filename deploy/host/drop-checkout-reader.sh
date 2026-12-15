#!/bin/bash
# Take a reader's access off a checkout that setup-agent-account.sh
# gave it: when a project's runner gets an account of its own, the
# server's user no longer reads the checkout.
#
#   drop-checkout-reader.sh <checkout> <reader>
#
# Run as root. It first runs check-path-unused.sh, and changes nothing
# while a unit names <checkout> or a process of <reader> works in it:
# either would fail at its next start, which may be long after this. On
# 2026-12-14 the server failed to start at the next deploy that way.
# Then it removes <reader>'s entries, its access and the default that
# new files inherit, from everything in <checkout>. Safe to run again.
#
# Afterwards restart each service <reader> runs and check it comes
# back. That shows now what would otherwise show at its next restart.
set -euo pipefail

die() {
  echo "drop-checkout-reader.sh: $*" >&2
  exit 2
}

[ $# -eq 2 ] || die 'usage: drop-checkout-reader.sh <checkout> <reader>'
checkout=$1
reader=$2

case $checkout in
  /*) ;;
  *) die "checkout must be an absolute path, not '$checkout'" ;;
esac
# Its real path, with no link in it: a link would change the access of
# wherever it led.
[ "$(realpath -m -- "$checkout")" = "$checkout" ] \
  || die "checkout must be written as its real path, with no link in it: '$checkout'"
[ "$checkout" != / ] || die 'the checkout cannot be /'
[ -d "$checkout" ] || die "$checkout is not a directory"
[ -d "$checkout/.git" ] || die "$checkout is not a git checkout"

[ "$(id -u)" -eq 0 ] || die 'run as root'
id -u -- "$reader" >/dev/null 2>&1 || die "no user '$reader'"
[ "$(id -u -- "$reader")" -ne 0 ] || die 'the reader must not be root'
command -v setfacl >/dev/null || die 'install the acl package first'

here=$(dirname -- "$(realpath -- "$0")")
"$here/check-path-unused.sh" --only "$reader" "$checkout" \
  || die 'nothing was changed'

# -P: never follow a link out of the checkout. Removing an entry that
# is not there is not an error, so a second run changes nothing.
setfacl -R -P -x "u:$reader" "$checkout"
find "$checkout" -type d -exec setfacl -x "d:u:$reader" {} +

echo "done: $reader no longer reads $checkout; restart each service $reader runs now, and check it comes back"
