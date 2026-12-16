"""Re-derive the shared vault key vectors independently of both native clients.

`tests/fixtures/measurement_summary_snapshot_v1.json` pins Android `summaryKeyPreimage`/
`summaryDatasetName` and their iOS twins. This third implementation recomputes every case from its
inputs, so a hand-edited preimage or dataset name cannot pass the native suites unnoticed.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from pathlib import Path

FIXTURE = Path(__file__).parent / "fixtures/measurement_summary_snapshot_v1.json"
EPOCH = dt.datetime(1970, 1, 1, tzinfo=dt.UTC)


def _micros(iso: str) -> str:
    delta = dt.datetime.fromisoformat(iso.replace("Z", "+00:00")) - EPOCH
    return str(delta.days * 86_400_000_000 + delta.seconds * 1_000_000 + delta.microseconds)


def _preimage(c: dict) -> str:
    return json.dumps(
        [
            c["family_id"],
            c["member_id"],
            c["metric_type"],
            c["custom_metric"],
            c["unit"],
            _micros(c["window_start"]),
            _micros(c["window_end_exclusive"]),
            c["tz"],
            1,
            1,
            c["hist_bins"],
            c["agp_slots"],
        ],
        separators=(",", ":"),
        ensure_ascii=False,
    )


def test_every_vector_re_derives_from_its_inputs():
    cases = json.loads(FIXTURE.read_text(encoding="utf-8"))["cases"]
    assert len(cases) >= 4
    for c in cases:
        pre = _preimage(c)
        assert c["preimage"] == pre, c["name"]
        digest = hashlib.sha256(pre.encode("utf-8")).hexdigest()
        assert c["dataset"] == f"measurement_summary_v1_{digest}", c["name"]


def test_the_vectors_pin_the_documented_spelling_rules():
    by_name = {c["name"]: c for c in json.loads(FIXTURE.read_text(encoding="utf-8"))["cases"]}
    z = by_name["custom_name_with_amp_slash_micro_z"]
    offset = by_name["custom_name_with_amp_slash_micro_offset"]
    # Z and +00:00 are one instant, so one key; non-ASCII, `&` and `/` are written unescaped.
    assert z["dataset"] == offset["dataset"]
    assert "µ" in z["preimage"] and "&" in z["preimage"] and "/" in z["preimage"]
    assert "\\u" not in z["preimage"] and " " not in z["preimage"].replace("Water & µ/day", "")
    # Explicit nulls, and a 48-slot glucose profile is never the 0-slot key.
    assert json.loads(by_name["glucose_label_0"]["preimage"])[3] is None
    assert by_name["glucose_profile_48"]["dataset"] != by_name["glucose_label_0"]["dataset"]
