#!/usr/bin/env bash
#
# Pre-push hook step (lefthook.yml passes it git's stdin): when a push includes migration
# changes, verify the WHOLE chain applies on a fresh database before it reaches GitHub — catching the fresh-DB-only
# bug class (a non-idempotent migration colliding with the create_all baseline, or a
# bad seed) that the SQLite test suite can't see.
#
# Runs scripts/check_migrations.sh (Docker-native: a real `alembic upgrade head`
# against a throwaway Postgres). Only fires when migrations/ actually changed in the
# pushed commits, so non-migration pushes stay instant.
#
# Skip a single push:        SKIP_MIGRATION_CHECK=1 git push
set -euo pipefail

[ "${SKIP_MIGRATION_CHECK:-}" = "1" ] && exit 0

ZERO="0000000000000000000000000000000000000000"
ROOT="$(git rev-parse --show-toplevel)"
changed=

# stdin lines: <local ref> <local sha> <remote ref> <remote sha>, one per pushed ref.
while read -r _local_ref local_sha _remote_ref remote_sha; do
  [ "$local_sha" = "$ZERO" ] && continue   # branch deletion — nothing to check
  if [ "$remote_sha" = "$ZERO" ]; then
    # New branch on the remote: diff against where it forks from the default branch.
    base=
    for default in origin/HEAD origin/main origin/master; do
      base="$(git merge-base "$local_sha" "$default" 2>/dev/null || true)"
      [ -n "$base" ] && break
    done
  else
    base="$remote_sha"
  fi
  if [ -n "$base" ]; then
    if [ -n "$(git diff --name-only "$base..$local_sha" -- migrations/ 2>/dev/null)" ]; then
      changed=1
    fi
  else
    changed=1   # can't determine a base (no origin yet) — check to be safe
  fi
done

[ -z "$changed" ] && exit 0

echo "pre-push: migrations changed — verifying they apply on a fresh database…"
if ! command -v docker >/dev/null 2>&1; then
  echo "pre-push: docker not found; cannot verify migrations locally." >&2
  echo "          Install docker, or push with SKIP_MIGRATION_CHECK=1 (CI still verifies)." >&2
  exit 1
fi

exec "$ROOT/scripts/check_migrations.sh"
