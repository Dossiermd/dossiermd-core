#!/usr/bin/env bash
# The strict clinical-correctness gate. Run from the repository root after provisioning the prerequisites:
#
#     bash scripts/check_clinical_gate.sh
#
# Requires Node 24, a locked Python 3.14 (DM_GATE_PYTHON, default python3.14) with the dev locks
# installed, installed npm packages, and JDK/Android SDK for Gradle. It installs nothing. Each step
# runs serially and its own exit code decides the gate; no trailing formatter can turn a failure
# into a pass. Swift needs a Mac: there, after `xcodegen generate` in ios/, run
#     xcodebuild -project DossierMD.xcodeproj -scheme DossierMD -destination 'platform=iOS Simulator,name=iPhone 15' test
# and record the result separately.
set -euo pipefail
cd "$(dirname "$0")/.."

PY="${DM_GATE_PYTHON:-python3.14}"
fail() { echo "check_clinical_gate: $*" >&2; exit 1; }

command -v "$PY" >/dev/null || fail "missing $PY (set DM_GATE_PYTHON)"
"$PY" -c 'import sys; sys.exit(0 if sys.version_info[:2] == (3, 14) else 1)' || fail "$PY is not Python 3.14"
command -v node >/dev/null || fail "missing node"
[ "$(node -p 'process.versions.node.split(".")[0]')" = "24" ] || fail "Node 24 is required"
[ -d web/node_modules ] && [ -d viewer/node_modules ] && [ -d shared/node_modules ] \
  || fail "npm packages are not installed (npm ci in shared, web, viewer)"

echo "== 1. Backend (non-network), clinical inventory and scanner mutations"
"$PY" -m pytest -q -m 'not network' --cov=app --cov-report=term
"$PY" scripts/clinical_consumer_inventory.py

echo "== 2. Lint and web"
"$PY" -m ruff check .
"$PY" -m ruff format --check .
npm --prefix shared run build
(cd web && npx tsc --noEmit -p . && npm test && npm run test:pages && npm run build && npm run build-storybook)
(cd admin && npm run build)

echo "== 3. Viewer, two identical builds against the committed dist"
before="$(sha256sum app/export/viewer_assets/* | sort)"
(cd viewer && npm test)
npm run build:viewer
first="$(sha256sum app/export/viewer_assets/* | sort)"
npm run build:viewer
[ "$first" = "$(sha256sum app/export/viewer_assets/* | sort)" ] || fail "viewer build is not deterministic"
[ "$before" = "$first" ] || fail "the committed viewer dist was stale"
(cd web && npx vitest run src/lib/viewerCoverage.test.ts)
"$PY" -m pytest -q tests/test_viewer_emit.py tests/test_viewer_assets.py tests/test_scaling_backup.py

echo "== 4. Real-stack browser journey and real-archive viewer e2e"
# Needs the isolated synthetic stack already up: Compose project dossiermd-clinical (docker-compose.yml
# + web/e2e/docker-compose.e2e.yml + web/e2e/docker-compose.clinical.yml, API on 27400) and the
# BUILT web preview on 27401 — exactly what .github/scripts/clinical-browser-gate.sh brings up.
[ -f web/e2e/clinical-correctness.spec.ts ] || fail "web/e2e/clinical-correctness.spec.ts is missing"
[ -d web/e2e/node_modules ] || fail "web/e2e packages are not installed (npm ci in web/e2e)"
curl --silent --fail --max-time 5 http://localhost:27400/readyz > /dev/null \
  || fail "the isolated clinical API is not answering on :27400 (see web/e2e/docker-compose.clinical.yml)"
curl --silent --fail --max-time 5 http://localhost:27401/login > /dev/null \
  || fail "the built web preview is not serving on :27401"
export DM_CLINICAL_ARCHIVE_DIR=/tmp/dossiermd-clinical-archives
rm -rf "$DM_CLINICAL_ARCHIVE_DIR"
"$PY" -m pytest -q tests/test_clinical_correctness.py -k real_archives
listed="$(cd web/e2e && npx playwright test --list --project=clinical-correctness)"
grep -q "clinical-correctness.spec.ts" <<< "$listed" || fail "clinical-correctness.spec.ts was not discovered"
(cd web/e2e && E2E_CLINICAL_PROJECT=dossiermd-clinical E2E_BASE_URL=http://localhost:27401 \
  E2E_API_URL=http://localhost:27400 npx playwright test --trace=off --project=clinical-correctness)
npm --prefix viewer run e2e:clinical
(cd viewer && npm run e2e:run)

echo "== 5. Android, full and unfiltered"
(cd android && flock /tmp/dossiermd-gradle.lock ./gradlew --no-daemon lintDebug createDebugUnitTestCoverageReport assembleDebug verifyRoborazziDebug)

echo "check_clinical_gate: all steps passed"
