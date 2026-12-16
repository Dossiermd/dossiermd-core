#!/usr/bin/env sh
# SPDX-License-Identifier: LicenseRef-PolyForm-Shield-1.0.0
# Licensed under the PolyForm Shield License 1.0.0: https://polyformproject.org/licenses/shield/1.0.0
# Required Notice: Copyright 2026 DossierMD (https://github.com/Dossiermd/dossiermd-core)
# DossierMD API quickstart: whoami -> roster -> push one reading.
# Needs: DOSSIERMD_URL, DOSSIERMD_API_KEY (see README.md). Uses curl + python3 (JSON pretty-print).
set -eu

: "${DOSSIERMD_URL:?set DOSSIERMD_URL (e.g. https://dossiermd.example.com)}"
: "${DOSSIERMD_API_KEY:?set DOSSIERMD_API_KEY (web: Settings -> Advanced -> Developer; Android/iOS: Settings -> Advanced -> API keys)}"

auth="Authorization: Bearer ${DOSSIERMD_API_KEY}"
api="${DOSSIERMD_URL%/}/api/v1"

echo "== whoami (which key, which family, which scopes) =="
curl -sf -H "$auth" "$api/whoami" | python3 -m json.tool

echo
echo "== family roster (Tier-0: names only, no health data) =="
curl -sf -H "$auth" "$api/members" | python3 -m json.tool

echo
echo "== push one weight reading (needs measurements:write) =="
# Grab the first member id to attach the reading to.
member_id=$(curl -sf -H "$auth" "$api/members" | python3 -c 'import json,sys; print(json.load(sys.stdin)[0]["id"])')
# The Idempotency-Key makes re-runs safe: the same key replays the first result
# instead of logging a duplicate. Mint a fresh one per logical reading.
curl -sf -H "$auth" -H "content-type: application/json" \
  -H "Idempotency-Key: quickstart-$(date +%Y%m%d)-example" \
  -d "{\"member_id\": \"${member_id}\", \"metric_type\": \"weight\", \"unit\": \"kg\", \"value\": 72.5}" \
  "$api/measurements" | python3 -m json.tool
