#!/usr/bin/env bash
# The built-browser accessibility gate (called by .github/workflows/web-browser.yml).
#
# Root-run. One disposable Compose project per run (PG + Redis + API + worker) with fresh random
# secrets and the built web/admin previews, then the focus / target / navigation / scrollbar
# journeys. Every nonzero exit blocks. The EXIT trap stops the previews, removes the
# project WITH its volumes and the generated .env, and keeps the original failure status.
# Never point this at a shared stack or a developer .env.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$root"

if [ -e .env ]; then
  echo "Refusing to run: .env exists. This runner only uses the disposable .env it generates." >&2
  exit 1
fi
for value in "${GITHUB_RUN_ID:-}" "${GITHUB_RUN_ATTEMPT:-}"; do
  case "$value" in
    '' | *[!0-9]*)
      echo "GITHUB_RUN_ID and GITHUB_RUN_ATTEMPT must be set and numeric." >&2
      exit 1
      ;;
  esac
done
export E2E_BROWSER_PROJECT="browser-gate-${GITHUB_RUN_ID}-${GITHUB_RUN_ATTEMPT}"
compose=(docker compose -p "$E2E_BROWSER_PROJECT"
  -f "$root/docker-compose.yml"
  -f "$root/web/e2e/docker-compose.e2e.yml"
  -f "$root/web/e2e/docker-compose.ci.yml")

random_secret() { python3 -c 'import base64, os; print(base64.b64encode(os.urandom(32)).decode())'; }
# URL-safe, for the tokens and the Postgres password (which sits inside a database URL).
random_token() { python3 -c 'import secrets; print(secrets.token_urlsafe(32))'; }
mask() { if [ -n "${GITHUB_ACTIONS:-}" ]; then echo "::add-mask::$1"; fi; }

# The separate fictional operator for shared-consumers.spec.ts. The password reaches the CLI
# through a private file, so it never appears in an argument list or a log.
export E2E_ADMIN_EMAIL=browser-gate@example.com
E2E_ADMIN_PASSWORD="$(random_secret)"
mask "$E2E_ADMIN_PASSWORD"
export E2E_ADMIN_PASSWORD

web_pid=""
admin_pid=""
env_created=0
cleanup() {
  local status=$?
  set +e
  for pid in "$web_pid" "$admin_pid"; do
    if [ -n "$pid" ]; then kill -- "-$pid" 2>/dev/null || kill "$pid" 2>/dev/null; fi
  done
  # Before the containers go: why a request failed is only in these logs.
  if [ "$status" -ne 0 ]; then "${compose[@]}" logs --no-color --tail 200 api kms >&2; fi
  if ! "${compose[@]}" down --volumes --remove-orphans >/dev/null 2>&1; then
    echo "Cleanup could not remove Compose project $E2E_BROWSER_PROJECT." >&2
    if [ "$status" -eq 0 ]; then status=1; fi
  fi
  if [ "$env_created" -eq 1 ]; then rm -f "$root/.env"; fi
  exit "$status"
}
trap cleanup EXIT

# Fresh disposable secrets, mode 600, never printed. Everything else is in docker-compose.ci.yml;
# the browser origins keep docker-compose.yml's loopback defaults (7401 patient, 7402 operator).
# The API migrates itself at startup (auto_create_schema), so /readyz can turn healthy for --wait.
umask 077
master_key="$(random_secret)"
jwt_secret="$(random_secret)"
mask "$master_key"
mask "$jwt_secret"
# Compose refuses to start without these (docker-compose.yml's required variables).
compose_secrets=""
for name in DM_POSTGRES_PASSWORD DM_KMS_SERVICE_TOKEN DM_KMS_WORKER_TOKEN DM_KMS_PROBE_TOKEN DM_AI_SERVICE_TOKEN DM_PARSER_RUNNER_TOKEN; do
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

# The worker's startup hook reads restore_replays, a table only Alembic creates, and the worker
# exits if it is missing. So: api first, migrate, then the worker.
"${compose[@]}" up -d --build --wait --wait-timeout 180 api
"${compose[@]}" exec -T api python -m app.cli migrate
"${compose[@]}" exec -T api alembic current
"${compose[@]}" up -d --wait --wait-timeout 180 worker
ready=0
for _ in $(seq 1 60); do
  if curl --silent --fail --max-time 5 http://localhost:7400/readyz > /dev/null; then ready=1; break; fi
  sleep 2
done
if [ "$ready" -ne 1 ]; then echo "The API did not answer /readyz with 200." >&2; exit 1; fi
# Capture first: `grep -q` exiting early would SIGPIPE `compose ps` and fail under pipefail.
services="$("${compose[@]}" ps --status running --services)"
if ! grep -qx worker <<< "$services"; then
  echo "The worker is not running." >&2
  exit 1
fi
npm --prefix shared ci --ignore-scripts
npm --prefix shared run build
npm --prefix web ci --ignore-scripts
npm --prefix admin ci --ignore-scripts
npm --prefix web/e2e ci --ignore-scripts
# Each client is built twice. `npm run build` first, exactly as a production build runs it (help-serving
# check, contrast check, tsc --noEmit, vite build and the browser-policy step), so a pull request
# still gets every one of those checks. That policy step approves only the reviewed same-origin
# /api, so the build the previews serve is a second, cross-origin `vite build` over the same dist:
# it points at this disposable loopback API and never reads dist-policy. It runs INSIDE each client
# directory: `npm --prefix X exec` keeps the caller's cwd, and vite resolves index.html from there.
npm --prefix web run build
npm --prefix admin run build
(cd web && VITE_API_URL=http://localhost:7400 VITE_BROWSER_CREDENTIALS=include npm exec -- vite build)
(cd admin && VITE_API_URL=http://localhost:7400 VITE_BROWSER_CREDENTIALS=include npm exec -- vite build)
(cd web/e2e && npx playwright install --with-deps chromium)

setsid npm --prefix web run preview -- --host localhost --port 7401 --strictPort > /dev/null 2>&1 &
web_pid=$!
setsid npm --prefix admin run preview -- --host localhost --port 7402 --strictPort > /dev/null 2>&1 &
admin_pid=$!
for origin in http://localhost:7401 http://localhost:7402; do
  served=0
  for _ in $(seq 1 60); do
    if curl --silent --fail --max-time 5 "$origin/login" > /dev/null; then served=1; break; fi
    sleep 1
  done
  if [ "$served" -ne 1 ]; then echo "The preview at $origin did not serve /login." >&2; exit 1; fi
done

# The CLI reads the password from a private file (stdin here, never an argument or the
# environment) and writes the one-use passkey enrollment code to a NEW private file, which is
# read back once and removed. The spec enrolls a virtual passkey with it. The code lives
# CAPABILITY_SECONDS (600 s, app/services/admin_factors.py), so it is minted only now, after the
# installs and builds, and the operator journey runs first: behind the patient journeys (several
# minutes now that each signs up with OPAQUE and signs in for real) it outlived the code.
E2E_ADMIN_ENROLLMENT_CODE="$("${compose[@]}" exec -T api sh -ec '
  umask 077
  dir="$(mktemp -d /tmp/browser-gate-operator.XXXXXX)"
  cat > "$dir/password"
  python -m app.cli create-admin --email "$1" --name "E2E Operator" \
    --password-file "$dir/password" --enrollment-file "$dir/enrollment" > /dev/null
  cat "$dir/enrollment"
  rm -rf "$dir"
' sh "$E2E_ADMIN_EMAIL" <<< "$E2E_ADMIN_PASSWORD")"
mask "$E2E_ADMIN_ENROLLMENT_CODE"
export E2E_ADMIN_ENROLLMENT_CODE

# --trace=off on every run: a trace records fill() values (operator and patient passwords) and
# cookies, and web-browser.yml uploads test-results/ when a run fails.
export CI=1
(
  cd web/e2e
  npx playwright test --trace=off tests/ci-admission-reset.spec.ts
  env E2E_BASE_URL=http://localhost:7401 E2E_API_URL=http://localhost:7400 npx playwright test --trace=off tests/shared-consumers.spec.ts
  env E2E_BASE_URL=http://localhost:7401 E2E_API_URL=http://localhost:7400 npx playwright test --trace=off tests/quick-add-reading.spec.ts tests/quick-add-dose.spec.ts tests/accessibility-appearance.spec.ts tests/measurement-back-entry.spec.ts tests/family-history-context.spec.ts tests/empty-state.spec.ts tests/schedule.spec.ts tests/measurements.spec.ts tests/create-form-retry.spec.ts
)
