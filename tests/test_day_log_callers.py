"""Every client screen that files a log under a day lets a fast clock's refusal be put right."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLIENTS = {
    "web/src": (("*.ts", "*.tsx"), "dayLogSender"),
    "android/app/src/main/java": (("*.kt",), "dayLogZone ="),
    "ios/DossierMD": (("*.swift",), "dayLogZone:"),
}


def test_every_day_log_can_be_put_right() -> None:
    for folder, (globs, marker) in CLIENTS.items():
        callers = [
            path
            for glob in globs
            for path in (ROOT / folder).rglob(glob)
            if ".test." not in path.name
            and re.search(r"measured_at\s*[:=]\s*hydrationMeasuredAt\(", path.read_text("utf-8"))
        ]
        assert len(callers) >= 2, f"no day logs found under {folder}"
        for path in callers:
            assert marker in path.read_text("utf-8"), f"{path.relative_to(ROOT)} lacks {marker}"
