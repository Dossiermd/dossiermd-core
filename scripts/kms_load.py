"""A bounded load driver for the key service's fair admission.

Runs a "service" scenario straight at a kms process: one flooding family (A), a well-behaved
family (B) below its allowance, and the readiness probe credential, at fixed offered-rate
stages. It records what the SERVICE answered — admitted/refused/timeouts per class, p50/p95/max
latency, the peak in-flight count — and writes a closed, redacted version-1 JSON report
(family labels A/B only; no AAD, UUID, token or wrap leaves the process).

This measures the driver's view of one kms process. It is NOT the full release evidence
(real API/worker/PG overlap, server-side loop delay, RSS/cgroup samplers, the
"application" scenario): that remains the owner's capacity gate
(tracked as an issue). Stdlib + httpx only, so it can be piped into the api image as stdin.

Credentials come from the environment (never argv): KMS_LOAD_URL, KMS_LOAD_SERVICE_TOKEN,
KMS_LOAD_PROBE_TOKEN. Usage:
    python scripts/kms_load.py --stages 10,50,100,200 --duration-seconds 180 \\
        --max-in-flight 64 --output /tmp/kms-service-capacity.json
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import time
import uuid

import httpx

REPORT_VERSION = 1
_CLASSES = ("family_a", "family_b", "probe")


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode()


class _Series:
    """Bounded: counters plus a fixed-size latency reservoir per class."""

    LIMIT = 4096

    def __init__(self) -> None:
        self.offered = self.admitted = self.refused = self.timeouts = self.errors = 0
        self.latencies: list[float] = []

    def record(self, outcome: str, seconds: float) -> None:
        setattr(self, outcome, getattr(self, outcome) + 1)
        if len(self.latencies) < self.LIMIT:
            self.latencies.append(seconds)

    def summary(self) -> dict[str, object]:
        ordered = sorted(self.latencies)

        def pct(q: float) -> float | None:
            return (
                round(ordered[min(len(ordered) - 1, int(q * len(ordered)))], 4) if ordered else None
            )

        return {
            "offered": self.offered,
            "admitted": self.admitted,
            "refused": self.refused,
            "timeouts": self.timeouts,
            "errors": self.errors,
            "p50_s": pct(0.50),
            "p95_s": pct(0.95),
            "max_s": round(ordered[-1], 4) if ordered else None,
        }


async def _one(
    client, token: str, body: dict, series: _Series, gate: asyncio.Semaphore, peak: list[int]
) -> None:
    async with gate:
        peak[1] += 1
        peak[0] = max(peak[0], peak[1])
        start = time.monotonic()
        try:
            response = await client.post(
                "/wrap", json=body, headers={"Authorization": f"Bearer {token}"}
            )
            outcome = (
                "admitted"
                if response.status_code == 200
                else "refused"
                if response.status_code == 503
                else "errors"
            )
        except httpx.TimeoutException:
            outcome = "timeouts"
        except httpx.HTTPError:
            outcome = "errors"
        finally:
            peak[1] -= 1
        series.record(outcome, time.monotonic() - start)


async def run_stage(
    url: str, service: str, probe: str, rate: int, duration: float, max_in_flight: int
) -> dict:
    families = {"family_a": uuid.uuid4(), "family_b": uuid.uuid4()}
    bodies = {
        name: {"dek": _b64(os.urandom(32)), "aad": _b64(f"family:{fid}".encode())}
        for name, fid in families.items()
    }
    bodies["probe"] = {"dek": _b64(bytes(32)), "aad": _b64(b"readyz")}
    series = {name: _Series() for name in _CLASSES}
    gate = asyncio.Semaphore(max_in_flight)
    peak = [0, 0]
    tasks: set[asyncio.Task[None]] = set()
    async with httpx.AsyncClient(
        base_url=url, timeout=5.0, limits=httpx.Limits(max_connections=max_in_flight)
    ) as client:
        start = time.monotonic()
        sent = 0
        while (elapsed := time.monotonic() - start) < duration:
            due = int(elapsed * rate)
            while sent < due:
                sent += 1
                # B stays well below its 600/min allowance; the probe at one per second.
                if sent % 50 == 0:
                    name, token = "family_b", service
                elif sent % max(2, rate) == 1:
                    name, token = "probe", probe
                else:
                    name, token = "family_a", service
                series[name].offered += 1
                task = asyncio.create_task(
                    _one(client, token, bodies[name], series[name], gate, peak)
                )
                tasks.add(task)
                task.add_done_callback(tasks.discard)
            await asyncio.sleep(0.005)
        await asyncio.gather(*tasks)
    return {
        "offered_rate_per_s": rate,
        "duration_s": duration,
        "achieved_rate_per_s": round(sent / duration, 2),
        "in_flight_peak": peak[0],
        "classes": {name: s.summary() for name, s in series.items()},
    }


def validate_report(report: object) -> dict:
    """Closed version-1 schema with real observations, or ValueError."""
    if not isinstance(report, dict) or report.get("version") != REPORT_VERSION:
        raise ValueError("not a version-1 report")
    if set(report) != {"version", "scenario", "max_in_flight", "stages"}:
        raise ValueError("unexpected report fields")
    stages = report["stages"]
    if not isinstance(stages, list) or not stages:
        raise ValueError("no stages")
    for stage in stages:
        classes = stage.get("classes", {})
        if set(classes) != set(_CLASSES):
            raise ValueError("missing class")
        if classes["family_a"]["admitted"] == 0 or classes["family_b"]["admitted"] == 0:
            raise ValueError("no admitted A or B work observed")
        if classes["probe"]["offered"] == 0:
            raise ValueError("no probe observations")
        if stage["in_flight_peak"] > report["max_in_flight"]:
            raise ValueError("in-flight bound exceeded")
    return report


async def main_async(args: argparse.Namespace) -> dict:
    url = os.environ["KMS_LOAD_URL"]
    service = os.environ["KMS_LOAD_SERVICE_TOKEN"]
    probe = os.environ["KMS_LOAD_PROBE_TOKEN"]
    stages = [
        await run_stage(url, service, probe, int(rate), args.duration_seconds, args.max_in_flight)
        for rate in args.stages.split(",")
    ]
    return validate_report(
        {
            "version": REPORT_VERSION,
            "scenario": "service",
            "max_in_flight": args.max_in_flight,
            "stages": stages,
        }
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--stages", default="10,50,100,200")
    parser.add_argument("--duration-seconds", type=float, default=180.0)
    parser.add_argument("--max-in-flight", type=int, default=64)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    report = asyncio.run(main_async(args))
    fd = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        json.dump(report, stream, indent=2)


if __name__ == "__main__":
    main()
