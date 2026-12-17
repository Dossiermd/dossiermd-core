#!/usr/bin/env bash
# The clinical real-stack browser journey and the viewer's real-archive run
# (called by the `browser` job of .github/workflows/clinical-browser-gate.yml).
#
# Root-run, after the locked backend is installed (python3 must import `app`). One disposable
# Compose project (`dossiermd-clinical`: PG + Redis + the API running `clinical_server:app` on
# 27400 + worker) with fresh random secrets, the BUILT web preview on 27401, then:
#   1. production-emitted fixture archives (rows, packed) via the ASGI test;
#   2. the web clinical journey (all four variants), which also downloads live-rows/live-packed
#      from the rebuilt API image through the real step-up;
#   3. the viewer over all four archives with file:// and no network.
# Every nonzero exit blocks. The EXIT trap stops the preview and removes the project WITH its
# volumes and the generated .env. Never point this at a shared stack or a developer .env.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$root"

if [ -e .env ]; then
  echo "Refusing to run: .env exists. This runner only uses the disposable .env it generates." >&2
  exit 1
fi
export E2E_CLINICAL_PROJECT=dossiermd-clinical
# Every account is device-custody: the browser's vault grants carry the real time and the server
# checks them within minutes, so the browser clock cannot be frozen at the fixture's own as-of.
# Instead the whole fixture moves, by WHOLE days, to the latest as-of not after now: the API's
# pinned clocks (clinical_server.py), the seeded readings (clinical-correctness.spec.ts), the
# invalid original (clinical_seed.py) and the live archives' viewer clock all read this one value.
DM_CLINICAL_AS_OF="$(python3 - <<'PY'
import datetime as dt, json
as_of = dt.datetime.fromisoformat(json.load(open("tests/fixtures/clinical_correctness.json"))["as_of"])
days = (dt.datetime.now(dt.UTC) - as_of).days
print((as_of + dt.timedelta(days=max(days, 0))).isoformat())
PY
)"
export DM_CLINICAL_AS_OF
export DM_CLINICAL_ARCHIVE_DIR="${DM_CLINICAL_ARCHIVE_DIR:-/tmp/dossiermd-clinical-archives}"
# The artifact root is wiped below, so it must be a dedicated directory under /tmp or the runner's
# temp directory — never the repository, a home directory or anything a typo could widen.
case "$DM_CLINICAL_ARCHIVE_DIR" in
  *..* | *//*) echo "DM_CLINICAL_ARCHIVE_DIR must be a plain absolute path." >&2; exit 1 ;;
  /tmp/?* | "${RUNNER_TEMP:-/nonexistent}"/?*) ;;
  *) echo "DM_CLINICAL_ARCHIVE_DIR must be a directory under /tmp or \$RUNNER_TEMP." >&2; exit 1 ;;
esac
compose=(docker compose -p "$E2E_CLINICAL_PROJECT"
  -f "$root/docker-compose.yml"
  -f "$root/web/e2e/docker-compose.e2e.yml"
  -f "$root/web/e2e/docker-compose.clinical.yml")

random_secret() { python3 -c 'import base64, os; print(base64.b64encode(os.urandom(32)).decode())'; }
# URL-safe, for the tokens and the Postgres password (which sits inside a database URL).
random_token() { python3 -c 'import secrets; print(secrets.token_urlsafe(32))'; }
mask() { if [ -n "${GITHUB_ACTIONS:-}" ]; then echo "::add-mask::$1"; fi; }

web_pid=""
env_created=0
cleanup() {
  local status=$?
  set +e
  if [ -n "$web_pid" ]; then kill -- "-$web_pid" 2>/dev/null || kill "$web_pid" 2>/dev/null; fi
  if ! "${compose[@]}" down --volumes --remove-orphans >/dev/null 2>&1; then
    echo "Cleanup could not remove Compose project $E2E_CLINICAL_PROJECT." >&2
    if [ "$status" -eq 0 ]; then status=1; fi
  fi
  if [ "$env_created" -eq 1 ]; then rm -f "$root/.env"; fi
  exit "$status"
}
trap cleanup EXIT

umask 077
master_key="$(random_secret)"
jwt_secret="$(random_secret)"
mask "$master_key"
mask "$jwt_secret"
# Compose refuses to start without these (docker-compose.yml's required variables).
compose_secrets=""
for name in DM_POSTGRES_PASSWORD DM_KMS_SERVICE_TOKEN DM_KMS_WORKER_TOKEN DM_KMS_PROBE_TOKEN DM_AI_SERVICE_TOKEN; do
  value="$(random_token)"
  mask "$value"
  compose_secrets+="$name=$value"$'\n'
done
env_created=1
{
  printf 'DM_MASTER_KEY=%s\n' "$master_key"
  printf 'DM_JWT_SECRET=%s\n' "$jwt_secret"
  printf 'DM_KMS_BACKEND=local\n'
  printf '%s' "$compose_secrets"
} > .env
chmod 600 .env
umask 022

rm -rf "$DM_CLINICAL_ARCHIVE_DIR"
mkdir -p "$DM_CLINICAL_ARCHIVE_DIR"

# The worker's startup hook reads restore_replays, a table only Alembic creates, and the worker
# exits if it is missing. So: api first, migrate, then the worker.
"${compose[@]}" up -d --build --wait --wait-timeout 180 api
"${compose[@]}" exec -T api python -m app.cli migrate
"${compose[@]}" up -d --wait --wait-timeout 180 worker
ready=0
for _ in $(seq 1 60); do
  if curl --silent --fail --max-time 5 http://localhost:27400/readyz > /dev/null; then ready=1; break; fi
  sleep 2
done
if [ "$ready" -ne 1 ]; then echo "The clinical API did not answer /readyz with 200." >&2; exit 1; fi

npm --prefix shared ci --ignore-scripts
npm --prefix shared run build
npm --prefix web ci --ignore-scripts
npm --prefix web/e2e ci --ignore-scripts
npm --prefix viewer ci --ignore-scripts
# `npm run build` first, exactly as a production build runs it (contrast, tsc, vite, browser policy). Its
# policy step approves only the reviewed same-origin /api, so the build the preview serves is a second,
# cross-origin `vite build` over the same dist, pointed at this disposable loopback API. It runs inside
# web/: `npm --prefix web exec` keeps the caller's cwd, where vite finds no index.html.
npm --prefix web run build
(cd web && VITE_API_URL=http://localhost:27400 VITE_BROWSER_CREDENTIALS=include npm exec -- vite build)
(cd web/e2e && npx playwright install --with-deps chromium)
(cd viewer && npx playwright install --with-deps chromium)

setsid npm --prefix web run preview -- --host localhost --port 27401 --strictPort > /dev/null 2>&1 &
web_pid=$!
served=0
for _ in $(seq 1 60); do
  if curl --silent --fail --max-time 5 http://localhost:27401/login > /dev/null; then served=1; break; fi
  sleep 1
done
if [ "$served" -ne 1 ]; then echo "The preview at http://localhost:27401 did not serve /login." >&2; exit 1; fi

export CI=1
# 1. The ASGI-emitted archives (rows, packed) at the fixture as-of.
python3 -m pytest -q -p no:cacheprovider tests/test_clinical_correctness.py -k real_archives
# 2. The web journey: discovery first, so a renamed or unmatched spec fails rather than passing empty.
(
  cd web/e2e
  listed="$(npx playwright test --list --project=clinical-correctness)"
  grep -q "clinical-correctness.spec.ts" <<< "$listed" || { echo "clinical-correctness.spec.ts was not discovered." >&2; exit 1; }
  env E2E_BASE_URL=http://localhost:27401 E2E_API_URL=http://localhost:27400 \
    npx playwright test --trace=off --project=clinical-correctness
)
# 3. The viewer over all four archives; a missing one fails.
npm --prefix viewer run e2e:clinical
