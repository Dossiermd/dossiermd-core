"""Host-measured disposable algorithm regressions, not parser isolation proof."""

from __future__ import annotations

import json
import os
import selectors
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

CASES = frozenset(
    {
        "extract_repeated_line",
        "extract_numeric_line",
        "extract_respiratory_suffix",
        "extract_many_lines",
        "extract_candidate_flood",
        "extract_merge_flood",
        "extract_unclosed_html",
        "extract_cda_depth",
        "extract_second_reader_rows",
        "extract_second_reader_bytes",
        "extract_legacy_rows",
        "extract_legacy_bytes",
        "extract_second_reader_context",
        "extract_second_reader_absent_context",
        "voice_journal_suffix",
        "voice_numeric_flood",
        "voice_long_digits",
        "voice_nonfinite",
        "voice_spoken_overflow",
        "voice_hypotheses",
        "health_csv",
        "health_apple_mixed",
        "health_fitbit_steps",
        "health_fitbit_mixed",
        "health_xml_text",
        "health_apple_bp",
        "health_google_fit",
        "health_libreview",
        "health_dexcom",
        "health_fitbit",
        "health_garmin",
        "health_columns",
        "health_cell",
        "health_row",
        "health_json_depth",
        "health_xml_depth",
        "health_unmatched_bp",
        "health_zip_codec",
        "health_zip_expansion",
        "health_chunk_retention",
        "audit_non_email",
        "audit_near_email",
        "audit_admitted_runs",
        "audit_guard_bypass",
        "malware_filename",
        "malware_multipart_warm",
        "malware_scan_full",
        "route_depth",
        "route_nested_points",
        "route_text",
        "route_point_flood",
        "route_valid_point_flood",
        "route_attribute",
        "route_utf16_attribute_le",
        "route_utf16_attribute_be",
        "route_fit_record_flood",
        "route_fit_nonrecord_flood",
        "route_fit_unknown_flood",
        "route_fit_session_flood",
        "route_fit_definition_flood",
        "route_fit_hr_array_flood",
        "route_fit_developer_lookup",
    }
)
MAX_REPORT_BYTES = 64 * 1024
# Test-harness deadlines (a watchdog), not production limits. They exist to catch runaway
# complexity (a quadratic path over 20,000 samples is about 1000x), not to time the host: the exact
# bound is the count assertions. Operation is 15 s (2026-10-29 amendment) because the
# slowest honest 4 MiB / 20,000-sample cases take 2.4-3.4 s here and over 5 s on a slow CI runner.
# Every sensitivity test derives its timings from this one dict.
PHASE_BUDGETS = {"startup": 30, "operation": 15, "verification": 5}
WATCHDOG_SECONDS = sum(PHASE_BUDGETS.values())


def process_peak_rss(pid: int | str) -> int:
    # Linux rusage carries the fork parent's high-water mark through exec.
    # VmHWM belongs to the executed process's address space, including freed peaks.
    try:
        status = Path(f"/proc/{pid}/status").read_text()
    except FileNotFoundError:
        return 0
    for line in status.splitlines():
        if line.startswith("VmHWM:"):
            return int(line.split()[1]) * 1024
    return 0  # The kernel has already released an exiting process's address space.


@dataclass(frozen=True)
class AlgorithmReport:
    elapsed_seconds: float
    cpu_seconds: float
    peak_rss_bytes: int
    timed_out: bool
    failure_code: str | None
    counts: dict[str, int]
    result: dict
    phase: str
    phase_metrics: dict[str, dict]


def run_case(case: str, *, size: int) -> AlgorithmReport:
    if case not in CASES or type(size) is not int or not 0 < size <= 4 * 1024**2:
        raise ValueError("invalid_algorithm_case")
    root = Path(__file__).resolve().parents[1]
    pythonpath = os.pathsep.join(filter(None, (str(root), os.environ.get("PYTHONPATH"))))
    env = dict(os.environ, PYTHONPATH=pythonpath, PYTHONDONTWRITEBYTECODE="1")
    for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
        env[name] = "1"
    started = time.monotonic()
    process = subprocess.Popen(  # noqa: S603 -- fixed worker and closed synthetic cases only
        [sys.executable, "-m", "tests.bounded_algorithm_worker", case, str(size)],
        cwd=root,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    output = bytearray()
    progress = {"phase": "startup", "phase_metrics": {}}
    phase_deadline = started + PHASE_BUDGETS["startup"]
    received = 0
    timed_out = False
    peak_rss = 0
    worker_started = False
    status = usage = None
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ, True)
            selector.register(process.stderr, selectors.EVENT_READ, False)
            while selector.get_map() or status is None:
                remaining = min(started + WATCHDOG_SECONDS, phase_deadline) - time.monotonic()
                if remaining <= 0:
                    timed_out = True
                    break
                for key, _ in selector.select(min(remaining, 0.02)):
                    chunk = os.read(key.fd, 4096)
                    if not chunk:
                        selector.unregister(key.fileobj)
                        continue
                    received += len(chunk)
                    if received > MAX_REPORT_BYTES:
                        raise AssertionError("algorithm_worker_report_limit")
                    if key.data:
                        output.extend(chunk)
                        while b"\n" in output:
                            line, _, rest = output.partition(b"\n")
                            output = bytearray(rest)
                            progress = json.loads(line)
                            worker_started = True
                            peak_rss = max(peak_rss, progress["peak_rss_bytes"])
                            phase = progress["phase"]
                            if phase in PHASE_BUDGETS:
                                phase_deadline = progress["phase_started"] + PHASE_BUDGETS[phase]
                                if phase == "startup":
                                    # Interpreter startup and Popen remain inside startup's deadline.
                                    phase_deadline = min(
                                        phase_deadline, started + PHASE_BUDGETS["startup"]
                                    )
                            for completed, metrics in progress["phase_metrics"].items():
                                if any(
                                    metrics[metric] > PHASE_BUDGETS[completed]
                                    for metric in ("elapsed_seconds", "cpu_seconds")
                                ):
                                    timed_out = True
                if timed_out:
                    break
                if worker_started:
                    peak_rss = max(peak_rss, process_peak_rss(process.pid))
                if status is None:
                    pid, child_status, child_usage = os.wait4(process.pid, os.WNOHANG)
                    if pid:
                        status, usage = child_status, child_usage
                        process.returncode = os.waitstatus_to_exitcode(status)
    finally:
        # Kill descendants even when the worker exited before closing an inherited pipe.
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        if status is None:
            _, status, usage = os.wait4(process.pid, 0)
            process.returncode = os.waitstatus_to_exitcode(status)
        process.stdout.close()
        process.stderr.close()
    elapsed = time.monotonic() - started
    assert usage is not None
    # A killed worker may leave a partial final line; progress retains the last full checkpoint.
    if process.returncode == -signal.SIGPROF:
        timed_out = True
    if timed_out:
        payload = {"failure_code": "watchdog_timeout", "counts": {}, "result": {}}
    else:
        assert process.returncode == 0, "algorithm_worker_failed"
        payload = progress
    return AlgorithmReport(
        elapsed_seconds=elapsed,
        cpu_seconds=usage.ru_utime + usage.ru_stime,
        peak_rss_bytes=peak_rss,
        timed_out=timed_out,
        failure_code=payload["failure_code"],
        counts=payload["counts"],
        result=payload["result"],
        phase=progress["phase"],
        phase_metrics=progress["phase_metrics"],
    )


def assert_fast_bounded(report: AlgorithmReport) -> None:
    assert not report.timed_out, report
    assert report.elapsed_seconds <= WATCHDOG_SECONDS, report
    assert report.cpu_seconds <= WATCHDOG_SECONDS, report
    assert 0 < report.peak_rss_bytes <= 2 * 1024**3, report
    assert report.phase == "complete", report
    assert report.phase_metrics.keys() == PHASE_BUDGETS.keys(), report
    for phase, budget in PHASE_BUDGETS.items():
        metrics = report.phase_metrics[phase]
        assert 0 <= metrics["elapsed_seconds"] <= budget, report
        assert 0 <= metrics["cpu_seconds"] <= budget, report
