#!/usr/bin/env bash
# An empty, migrated test database and an empty Redis, in the job's own service containers.
# Used before the database tests and again before their retry: many of them sign up a fixed
# address, which a second run on the same data refuses.
set -euo pipefail

for name in dossiermd dossiermd_migration; do
  docker exec "$PG_SERVICE_ID" dropdb --username=dossiermd --maintenance-db=postgres --if-exists --force "$name"
  docker exec "$PG_SERVICE_ID" createdb --username=dossiermd --maintenance-db=postgres --owner=dossiermd "$name"
done
docker exec "$REDIS_SERVICE_ID" redis-cli flushall
PYTHONPATH="$PWD" python -m app.cli migrate
