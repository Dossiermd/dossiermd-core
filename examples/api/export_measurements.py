#!/usr/bin/env python3
# SPDX-License-Identifier: LicenseRef-PolyForm-Shield-1.0.0
# Licensed under the PolyForm Shield License 1.0.0: https://polyformproject.org/licenses/shield/1.0.0
# Required Notice: Copyright 2026 DossierMD (https://github.com/Dossiermd/dossiermd-core)
"""Export a metric's readings to CSV via the DossierMD public API.

Stdlib only (Python 3.10+). Needs a read-capable key (measurements:read):

    export DOSSIERMD_URL="https://dossiermd.example.com"
    export DOSSIERMD_API_KEY="dmk_..."
    python3 export_measurements.py --metric weight --out weight.csv

Pages through GET /api/v1/measurements with limit/offset; respects 429 backoff.
"""

from __future__ import annotations

import argparse
import csv
import ipaddress
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

PAGE = 500


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect: urllib would resend the Authorization header to the new host."""

    def redirect_request(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def _check_base(base: str) -> None:
    """https only, except plain http to this machine: the key must not cross a network in clear."""
    parsed = urllib.parse.urlsplit(base)
    host = parsed.hostname or ""
    if parsed.scheme == "https" and host:
        return
    if parsed.scheme == "http" and (host == "localhost" or _is_loopback(host)):
        return
    sys.exit("DOSSIERMD_URL must be https:// (plain http only for localhost)")


def _is_loopback(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _retry_after(value: str | None) -> int:
    try:
        return max(1, int(value or "5"))
    except ValueError:  # an HTTP date: wait a fixed while instead
        return 5


def _get(base: str, key: str, path: str, params: dict) -> list[dict]:
    _check_base(base)
    url = f"{base}/api/v1{path}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {key}"})  # noqa: S310
    while True:
        try:
            with _OPENER.open(req) as res:  # scheme checked above, redirects refused
                return json.load(res)
        except urllib.error.HTTPError as e:
            if e.code == 429:  # rate limited: honour Retry-After and try again
                wait = _retry_after(e.headers.get("Retry-After"))
                print(f"rate limited — waiting {wait}s", file=sys.stderr)
                time.sleep(wait)
                continue
            raise


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--metric", default="weight", help="metric_type (e.g. weight, blood_glucose)")
    ap.add_argument("--member", default=None, help="optional member id (default: all members)")
    ap.add_argument("--out", default="-", help="CSV path (default: stdout)")
    args = ap.parse_args()

    base = os.environ.get("DOSSIERMD_URL", "").rstrip("/")
    key = os.environ.get("DOSSIERMD_API_KEY", "")
    if not base or not key:
        sys.exit("set DOSSIERMD_URL and DOSSIERMD_API_KEY (see README.md)")

    rows: list[dict] = []
    offset = 0
    while True:
        params: dict = {"metric_type": args.metric, "limit": PAGE, "offset": offset}
        if args.member:
            params["member_id"] = args.member
        page = _get(base, key, "/measurements", params)
        rows.extend(page)
        if len(page) < PAGE:
            break
        offset += PAGE

    out = sys.stdout if args.out == "-" else open(args.out, "w", newline="")
    writer = csv.writer(out)
    writer.writerow(
        ["measured_at", "member_id", "metric_type", "value", "value2", "unit", "source"]
    )
    for m in rows:
        writer.writerow(
            [
                m["measured_at"],
                m["member_id"],
                m["metric_type"],
                m["value"],
                m.get("value2") or "",
                m["unit"],
                m.get("source") or "",
            ]
        )
    if out is not sys.stdout:
        out.close()
        print(f"wrote {len(rows)} readings to {args.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
