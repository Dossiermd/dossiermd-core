#!/usr/bin/env bash
# The production Compose sign-in gate (called by .github/workflows/selfhost.yml).
#
#     selfhost-gate.sh [full|quickstart]
#
# Builds every image of compose.selfhost.yml (full, the default) or compose.quickstart.yml
# from this checkout, starts the stack the way the
# install guide does (production settings from scripts/make_env.py, then the host names and
# SMTP), with a local mail catcher and the edge's local certificate authority, and runs
# web/e2e/selfhost/signin.spec.ts: register, verify the email, sign out, sign in. Fictional
# data only. The EXIT trap removes the project WITH its volumes and the generated .env.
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
  full) file=compose.selfhost.yml; make_env_flags=(); logged=(migrate api worker parser-runner edge) ;;
  quickstart) file=compose.quickstart.yml; make_env_flags=(--quick-start); logged=(server) ;;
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
# writes them. make_env.py never prints a secret.
env_created=1
python3 scripts/make_env.py "${make_env_flags[@]}" --app-host app.dossier.test --admin-host admin.dossier.test \
  --controller "CI" --smtp-host mailpit --smtp-port 1025 --smtp-no-tls \
  --email-from dossiermd@dossier.test < /dev/null > /dev/null
if [ -n "${GITHUB_ACTIONS:-}" ]; then
  grep -E '^DM_[A-Z_]*(KEY|SECRET|TOKEN|SEED|PASSWORD)=.' .env | cut -d= -f2- | sed 's/^/::add-mask::/'
fi
cat >> .env <<'SETTINGS'
DM_EDGE_BIND=127.0.0.1
DM_EDGE_GLOBAL_OPTIONS=local_certs
SETTINGS

"${compose[@]}" build
"${compose[@]}" up -d --wait --wait-timeout 300

# The edge answers over HTTPS with its local authority's certificate.
curl --silent --fail --insecure --max-time 10 \
  --resolve app.dossier.test:443:127.0.0.1 https://app.dossier.test/api/health > /dev/null

npm --prefix web/e2e ci --ignore-scripts
(cd web/e2e && npx playwright install --with-deps chromium)
(cd web/e2e && npx playwright test -c selfhost.playwright.config.ts)
