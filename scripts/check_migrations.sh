#!/usr/bin/env bash
# Reproduce the CI "Stack smoke" migration step locally, Docker-native: run
# `alembic upgrade head` against a FRESH Postgres (pgvector). Catches fresh-DB-only
# migration bugs (a non-idempotent op that collides with the create_all baseline, a
# bad seed) before they reach GitHub. These are invisible to the SQLite test suite
# and to a dev DB that evolved one migration at a time — they only show on a clean
# `upgrade head`.
#
# Usage:  ./scripts/check_migrations.sh
# Needs:  docker (compose v2) + a .env file (same prerequisites as running the stack).
set -euo pipefail

PROJECT="dossiermd-migcheck"
ROOT="$(git rev-parse --show-toplevel)"
cd "$ROOT"

if ! docker compose version >/dev/null 2>&1; then
  echo "check_migrations: docker compose (v2) not found." >&2
  exit 1
fi

# Isolated project name => its own fresh pgdata volume; down -v wipes it afterwards,
# so this never touches your real dev database.
cleanup() { docker compose -p "$PROJECT" down -v --remove-orphans >/dev/null 2>&1 || true; }
trap cleanup EXIT
cleanup  # clear any leftovers from a previous interrupted run

echo "==> Building the API image + a throwaway Postgres, then: python -m app.cli migrate"
# --build  => the image reflects the CURRENT migrations/ + models (not a stale layer).
# run api  => waits for the db healthcheck (compose depends_on: service_healthy).
if docker compose -p "$PROJECT" run --rm --build api python -m app.cli migrate; then
  echo "==> OK: migrations apply cleanly on a fresh database."
else
  echo "==> FAIL: migrations did not apply on a fresh database (see error above)." >&2
  exit 1
fi

echo "==> Downgrade round-trip: the last 10 migrations stay reversible"
if docker compose -p "$PROJECT" run --rm api sh -c 'n=$(python -c "from alembic.config import Config; from alembic.script import ScriptDirectory; print(min(10, len(list(ScriptDirectory.from_config(Config(\"alembic.ini\")).walk_revisions())) - 1))"); [ "$n" -eq 0 ] || { alembic downgrade "-$n" && alembic upgrade head; }'; then
  echo "==> OK: last-10 downgrade + re-upgrade round-trips cleanly."
else
  echo "==> FAIL: a recent migration's downgrade (or the re-upgrade) broke (see error above)." >&2
  exit 1
fi
