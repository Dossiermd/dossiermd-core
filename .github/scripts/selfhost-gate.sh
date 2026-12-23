#!/usr/bin/env bash
# The production Compose first-use gate (called by .github/workflows/selfhost.yml).
#
#     selfhost-gate.sh [full|quickstart]
#
# Builds every image of compose.selfhost.yml (full, the default) or compose.quickstart.yml
# from this checkout, starts the stack the way the
# install guide does (production settings from scripts/make_env.py, then the host names and
# SMTP), with a local mail catcher and the edge's local certificate authority, and runs
# web/e2e/selfhost: a new person signs up, goes through the whole setup, opens what they
# uploaded, downloads an archive and signs in again; and the first operator adds a passkey and
# signs in to the console on its own port. Then the services' logs must hold no warning
# (scripts/check_service_logs.py). Fictional data only.
# The EXIT trap removes the project WITH its volumes and the generated .env.
# Never point this at a real installation or a developer .env.
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$root"

if [ -e .env ]; then
  echo "Refusing to run: .env exists. This runner only uses the disposable .env it writes." >&2
  exit 1
fi
setup="${1:-full}"
case "$setup" in
  full) file=compose.selfhost.yml; make_env_flags=(); logged=(migrate kms api worker parser-runner edge)
    # The full setup is where uploads are scanned.
    extra="DM_CLAMAV_HOST=clamav COMPOSE_PROFILES=scan"
    edge=edge; operator=(worker python -m app.cli); as_app=(worker) ;;
  quickstart) file=compose.quickstart.yml; make_env_flags=(--quick-start); logged=(server parser-runner)
    extra="DM_PARSER_SANDBOX=true COMPOSE_PROFILES=documents"
    edge=server; operator=(server dossiermd-server); as_app=(server dossiermd-server exec) ;;
  *) echo "usage: $0 [full|quickstart]" >&2; exit 2 ;;
esac
project="selfhost-gate-$setup-${GITHUB_RUN_ID:-local}-${GITHUB_RUN_ATTEMPT:-0}"
compose=(docker compose -p "$project" -f "$file" -f web/e2e/compose.selfhost.ci.yml)

env_created=0
cleanup() {
  local status=$?
  set +e
  if [ "$status" -ne 0 ]; then "${compose[@]}" ps -a; "${compose[@]}" logs --no-color --tail 80 "${logged[@]}"; fi
  "${compose[@]}" down --volumes --remove-orphans > /dev/null 2>&1
  if [ "$env_created" -eq 1 ]; then rm -f "$root/.env"; fi
  exit "$status"
}
trap cleanup EXIT

# Production settings with fresh secrets and the answers as flags, as the install guide
# writes them. make_env.py never prints a secret. --internet leaves the address out, because the
# lines below keep this stack on 127.0.0.1, which is no address for a real server.
env_created=1
python3 scripts/make_env.py "${make_env_flags[@]}" --app-host app.dossier.test --admin-host admin.dossier.test \
  --controller "CI" --smtp-host mailpit --smtp-port 1025 --smtp-no-tls \
  --email-from dossiermd@dossier.test --internet < /dev/null > /dev/null
if [ -n "${GITHUB_ACTIONS:-}" ]; then
  grep -E '^DM_[A-Z_]*(KEY|SECRET|TOKEN|SEED|PASSWORD)=.' .env | cut -d= -f2- | sed 's/^/::add-mask::/'
fi
cat >> .env <<'SETTINGS'
DM_EDGE_BIND=127.0.0.1
DM_EDGE_GLOBAL_OPTIONS=local_certs
SETTINGS
tr ' ' '\n' <<< "$extra" >> .env

"${compose[@]}" build
"${compose[@]}" up -d --wait --wait-timeout 300

# The edge answers over HTTPS with its local authority's certificates: the web app on its port
# and the operator console on its own. "Healthy" does not mean both certificates exist, and
# Caddy tries again 60 seconds after a failed attempt, so these two requests wait for them, for
# a bounded time. The checks below can then rely on both names completing a TLS handshake.
for address in app.dossier.test:443 admin.dossier.test:7402; do
  curl --silent --show-error --fail --insecure --max-time 10 \
    --retry 30 --retry-delay 5 --retry-max-time 150 --retry-all-errors \
    --resolve "$address:127.0.0.1" "https://$address/api/health" > /dev/null
done

# The operator console: by default only this server can open its port, and the web app's port
# serves neither the console nor its API, whatever name is asked for.
test "$("${compose[@]}" port "$edge" 7402)" = 127.0.0.1:7402
for request in "admin.dossier.test /" "admin.dossier.test /api/health" "app.dossier.test /api/admin/auth/me"; do
  read -r host path <<< "$request"
  answer="$(curl --silent --insecure --max-time 10 --resolve "$host:443:127.0.0.1" "https://$host$path")"
  if [ -n "$answer" ]; then echo "https://$host$path answered on the web app's port" >&2; exit 1; fi
done

# Both apps' scripts arrive compressed and are kept by the browser, the page is checked every
# time, a missing script is a 404, and the API's own answers pass through as they are.
headers() {
  curl --silent --show-error --insecure --max-time 10 --output /dev/null --dump-header - \
    --header 'Accept-Encoding: gzip' --resolve "$1:127.0.0.1" "https://$1$2" | tr -d '\r' | tr '[:upper:]' '[:lower:]'
}
expect() {
  grep -q -- "$3" <<< "$(headers "$1" "$2")" || { echo "https://$1$2 did not answer with: $3" >&2; exit 1; }
}
for address in app.dossier.test:443 admin.dossier.test:7402; do
  script="$(curl --silent --show-error --insecure --max-time 10 --resolve "$address:127.0.0.1" "https://$address/" \
    | grep -oE '/assets/[A-Za-z0-9_-]+\.js' | head -n 1)"
  expect "$address" "$script" '^content-encoding: gzip$'
  expect "$address" "$script" '^cache-control: public, max-age=31536000, immutable$'
  expect "$address" / '^cache-control: no-cache$'
  expect "$address" /assets/missing-00000000.js '^http/[0-9.]* 404'
  expect "$address" /assets/missing-00000000.js '^cache-control: no-cache$'
  expect "$address" /api/health '^http/[0-9.]* 200'
  api="$(headers "$address" /api/health)"
  if grep -qE '^(content-encoding:|cache-control: .*immutable)' <<< "$api"; then
    echo "the edge changed the API's answer on $address" >&2; exit 1
  fi
done

npm --prefix web/e2e ci --ignore-scripts
(cd web/e2e && npx playwright install --with-deps chromium)

# The first operator, as the guide "Create an operator account" makes one.
E2E_OPERATOR_PASSWORD="Gate-$(openssl rand -hex 16)"
"${compose[@]}" exec -T "${as_app[@]}" sh -c \
  'mkdir -p -m 700 /tmp/operator && umask 077 && cat > /tmp/operator/password' <<< "$E2E_OPERATOR_PASSWORD"
"${compose[@]}" exec -T "${operator[@]}" create-admin --email operator@example.com \
  --password-file /tmp/operator/password --enrollment-file /tmp/operator/enroll.txt
E2E_OPERATOR_CODE="$("${compose[@]}" exec -T "${as_app[@]}" cat /tmp/operator/enroll.txt)"
export E2E_OPERATOR_PASSWORD E2E_OPERATOR_CODE
(cd web/e2e && E2E_SETUP="$setup" npx playwright test -c selfhost.playwright.config.ts)

"${compose[@]}" logs --no-color --no-log-prefix "${logged[@]}" | python3 scripts/check_service_logs.py
