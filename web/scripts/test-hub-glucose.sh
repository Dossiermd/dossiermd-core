#!/usr/bin/env bash
# Cross-stack regression: real public share / print responses -> shared React renderer.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."
DM_HUB_RENDER_RESPONSES=$(mktemp -d)
export DM_HUB_RENDER_RESPONSES
trap 'rm -rf "$DM_HUB_RENDER_RESPONSES"' EXIT

PYTHONDONTWRITEBYTECODE=1 "${DM_TEST_PYTHON:-python3}" -m pytest \
  -p no:cacheprovider -W ignore tests/test_measurement_summary_consumers.py \
  -k glucose_egress_renderer_responses
cd web
npm_config_offline=true npx --no-install vitest run \
  --config vitest.integration.config.ts integration/hubGlucose.test.tsx "$@"
