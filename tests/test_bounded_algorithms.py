"""Residual response regressions and inherited resource evidence."""

import logging
import sys
from dataclasses import replace

import pytest

from tests.bounded_algorithm_helpers import (
    PHASE_BUDGETS,
    WATCHDOG_SECONDS,
    assert_fast_bounded,
    run_case,
)

STARTUP_BUDGET = PHASE_BUDGETS["startup"]
OPERATION_BUDGET = PHASE_BUDGETS["operation"]


@pytest.mark.security_foundation
@pytest.mark.parametrize(
    "case,size",
    [
        ("route_depth", 65),
        ("route_nested_points", 65),
        ("route_text", 1024**2 + 1),
        ("route_point_flood", 100_001),
        ("route_attribute", 1024**2 + 1),
        ("route_fit_record_flood", 100_001),
        ("route_fit_definition_flood", 100_001),
        ("route_fit_hr_array_flood", 1001),
    ],
)
def test_route_xml_and_route_fit_refuse_before_allocation(case, size):
    report = run_case(case, size=size)
    assert_fast_bounded(report)
    assert report.failure_code == "input_limit_exceeded"
    assert report.result == {}
    assert report.counts["max_depth"] <= 64
    assert report.counts["max_element_text_bytes"] <= 1024**2
    assert report.counts["point_allocations"] <= 100_000
    assert report.counts["peak_sdk_state_slots"] <= 100_000


@pytest.mark.security_foundation
def test_route_xml_valid_point_budget_exact_limit():
    report = run_case("route_valid_point_flood", size=100_000)
    assert_fast_bounded(report)
    assert report.failure_code is None
    assert report.result == {"points": 100_000}
    assert report.counts["point_slots"] == 100_000
    assert report.counts["retained_points"] == 100_000


@pytest.mark.security_foundation
@pytest.mark.parametrize(
    "case", ["route_fit_nonrecord_flood", "route_fit_unknown_flood", "route_fit_session_flood"]
)
@pytest.mark.parametrize("size", [20_001, 100_001])
def test_route_fit_unused_sdk_messages_are_not_retained(case, size):
    report = run_case(case, size=size)
    assert_fast_bounded(report)
    assert report.failure_code is None
    assert report.counts["point_slots"] == 0
    assert report.counts["retained_unused_sdk_messages"] == 0
    assert report.counts["retained_session_sports"] <= 1
    assert report.counts["peak_sdk_state_slots"] <= 100_000


@pytest.mark.security_foundation
@pytest.mark.parametrize("size", [2001, 16000])
def test_route_fit_developer_lookup_work_is_linear(size):
    report = run_case("route_fit_developer_lookup", size=size)
    assert_fast_bounded(report)
    assert report.failure_code is None and report.result == {}
    assert report.counts["developer_field_visits"] <= 2 * size
    assert report.counts["peak_sdk_state_slots"] <= 100_000


@pytest.mark.security_foundation
@pytest.mark.parametrize("case", ["route_utf16_attribute_le", "route_utf16_attribute_be"])
def test_route_xml_utf16_attribute_refuses_before_expat_callback(case):
    report = run_case(case, size=1024**2 + 1)
    assert_fast_bounded(report)
    assert report.failure_code == "input_limit_exceeded"
    assert report.result == {}
    assert report.counts["xml_start_calls"] == 0


# Every test here measures a worker's time or memory budget: `timing` keeps them out of the
# parallel CI run, where neighbouring workers made the budgets overrun.
pytestmark = [pytest.mark.security_foundation, pytest.mark.timing]


def _assert_audit_bounds(report):
    assert_fast_bounded(report)
    assert report.failure_code is None
    assert report.counts["scanner_input_chars"] <= 200 + 500
    assert 0 < report.counts["audit_opcodes"] <= 256 * (200 + 500 + 1)
    assert 0 < report.counts["scanner_opcodes"] <= report.counts["audit_opcodes"]
    assert 0 < report.counts["audit_peak_alloc_bytes"] <= 64 * 1024


def _assert_oversized_audit(report):
    _assert_audit_bounds(report)
    assert report.result == {
        "resource": None,
        "reason": "Action recorded.",
        "evidence_ids": [],
        "redacted": "[redacted]",
    }


@pytest.mark.parametrize("case", ["audit_non_email", "audit_near_email"])
def test_inherited_guard_has_shared_resource_and_work_evidence(case):
    reports = [run_case(case, size=size) for size in (1024**2, 4 * 1024**2)]
    for report in reports:
        _assert_oversized_audit(report)
    assert reports[0].counts["audit_opcodes"] == reports[1].counts["audit_opcodes"]


def test_admitted_redactor_and_projection_keep_their_exact_semantics():
    report = run_case("audit_admitted_runs", size=500)
    _assert_audit_bounds(report)
    assert report.result["exact_vectors"] is True
    assert report.counts["vectors"] >= 30


def test_resource_assertions_detect_a_test_only_guard_bypass():
    report = run_case("audit_guard_bypass", size=701)
    assert_fast_bounded(report)
    # The same assertions must reject a bypass; never mutate the production module on disk.
    with pytest.raises(AssertionError):
        _assert_oversized_audit(report)
    assert report.counts["scanner_input_chars"] > 700


@pytest.mark.parametrize(
    "case", ["malware_filename", "malware_multipart_warm", "malware_scan_full"]
)
def test_positive_scan_rejection_has_fixed_response_and_committed_audit(case):
    report = run_case(case, size=4 * 1024**2 if case == "malware_filename" else 4096)
    assert_fast_bounded(report)
    assert report.failure_code is None
    assert report.result["committed_safe_audit"] is True
    assert report.counts["malware_actions"] == 1
    assert report.counts["parser_calls"] == 0
    assert report.counts["clinical_writes"] == 0
    assert report.counts["storage_writes"] == 0
    if case != "malware_filename":
        assert report.result["status"] == 422
        assert report.result["fixed_response"] is True
    assert report.result["no_sentinels"] is True


@pytest.mark.parametrize(
    "sink",
    ["app_info", "access_info", "access_extra", "stdout", "stderr", "teardown"],
)
async def test_log_check_detects_emitted_sentinels(monkeypatch, sink):
    import app.api.uploads as uploads
    from tests import conftest
    from tests.bounded_algorithm_worker import malware_case

    original = uploads.record_malware_block
    access = logging.getLogger("dossiermd.access")
    assert access.propagate is False

    def emit_sentinel():
        if sink == "app_info":
            logging.getLogger("app.api.uploads").info("PATIENT_SENTINEL")
        elif sink == "access_info":
            access.info("PATIENT_SENTINEL")
        elif sink == "access_extra":
            access.info("fixed text", extra={"detail": "SIGNATURE_SENTINEL"})
        else:
            print("SIGNATURE_SENTINEL", file=sys.stdout if sink == "stdout" else sys.stderr)

    async def leaking_block(*args, **kwargs):
        emit_sentinel()
        await original(*args, **kwargs)

    if sink == "teardown":
        fixture = conftest.client.__wrapped__

        async def leaking_fixture(*args):
            async for client in fixture(*args):
                yield client
            emit_sentinel()

        monkeypatch.setattr(conftest.client, "__wrapped__", leaking_fixture)
    else:
        monkeypatch.setattr(uploads, "record_malware_block", leaking_block)

    counts, result = await malware_case("malware_filename", 4096, conftest)
    assert counts["malware_actions"] == 1
    assert result["committed_safe_audit"] is True
    assert result["no_sentinels"] is False


def test_worker_asserts_each_phase_budget_and_whole_process_rss():
    report = run_case("audit_non_email", size=1024**2)
    assert_fast_bounded(report)
    assert report.phase == "complete"
    assert report.cpu_seconds > 0
    for phase, budget in PHASE_BUDGETS.items():
        metrics = report.phase_metrics[phase]
        assert 0 < metrics["elapsed_seconds"] <= report.elapsed_seconds
        # A very short verification phase can fall below the CPU clock's resolution.
        assert 0 <= metrics["cpu_seconds"] <= report.cpu_seconds
        assert 0 < metrics["peak_rss_bytes"] <= report.peak_rss_bytes
        for metric in ("elapsed_seconds", "cpu_seconds"):
            over_budget = {**report.phase_metrics, phase: {**metrics, metric: budget + 0.001}}
            with pytest.raises(AssertionError):
                assert_fast_bounded(replace(report, phase_metrics=over_budget))
    assert (
        sum(m["elapsed_seconds"] for m in report.phase_metrics.values()) <= report.elapsed_seconds
    )
    assert sum(m["cpu_seconds"] for m in report.phase_metrics.values()) <= report.cpu_seconds
    with pytest.raises(AssertionError):
        assert_fast_bounded(replace(report, elapsed_seconds=WATCHDOG_SECONDS + 0.001))
    with pytest.raises(AssertionError):
        assert_fast_bounded(replace(report, cpu_seconds=WATCHDOG_SECONDS + 0.001))
    with pytest.raises(AssertionError):
        assert_fast_bounded(replace(report, peak_rss_bytes=2 * 1024**3 + 1))


def _run_worker_script(monkeypatch, script):
    import tests.bounded_algorithm_helpers as helpers

    popen = helpers.subprocess.Popen

    def synthetic_worker(*args, **kwargs):
        # Keep the real checkpoint protocol, CPU timers and parent watchdog.
        return popen(
            [
                sys.executable,
                "-c",
                "import time\n"
                "from tests.bounded_algorithm_worker import WorkerMetrics\n"
                "metrics = WorkerMetrics()\n" + script,
            ],
            **kwargs,
        )

    monkeypatch.setattr(helpers.subprocess, "Popen", synthetic_worker)
    return run_case("audit_non_email", size=1024)


@pytest.mark.parametrize("worker_bytes", [0, 128 * 1024**2])
def test_worker_rss_tracks_its_own_peak_after_exec(monkeypatch, worker_bytes):
    # fork/exec can inherit pytest's ru_maxrss, which grows across the full suite.
    parent_allocation = bytearray(96 * 1024**2)
    report = _run_worker_script(
        monkeypatch,
        "metrics.advance('operation')\n"
        f"allocation = bytearray({worker_bytes})\n"
        "del allocation\n"
        "metrics.advance('verification')\n"
        "metrics.advance('complete')\n"
        "metrics.emit(failure_code=None, counts={}, result={})\n",
    )
    assert_fast_bounded(report)
    if worker_bytes:
        assert report.peak_rss_bytes >= worker_bytes
        assert report.phase_metrics["operation"]["peak_rss_bytes"] >= worker_bytes
    else:
        assert 0 < report.peak_rss_bytes < len(parent_allocation)
        assert all(
            0 < metrics["peak_rss_bytes"] < len(parent_allocation)
            for metrics in report.phase_metrics.values()
        )


@pytest.mark.parametrize("phase, budget", list(PHASE_BUDGETS.items()))
def test_watchdog_kills_each_stalled_phase_at_its_budget(monkeypatch, phase, budget):
    script = ""
    if phase != "startup":
        script += "metrics.advance('operation')\n"
    if phase == "verification":
        script += "metrics.advance('verification')\n"
    report = _run_worker_script(monkeypatch, script + f"time.sleep({budget + 1})\n")
    assert report.timed_out is True
    assert report.failure_code == "watchdog_timeout"
    assert report.phase == phase
    assert budget <= report.elapsed_seconds < budget + 1
    assert report.cpu_seconds > 0
    assert report.peak_rss_bytes > 0
    with pytest.raises(AssertionError):
        assert_fast_bounded(report)


@pytest.mark.parametrize("clock", ["wall", "cpu"])
def test_slow_startup_then_fast_operation_passes(monkeypatch, clock):
    delay = (
        f"time.sleep({OPERATION_BUDGET + 0.2})\n"
        if clock == "wall"
        else f"until = time.process_time() + {OPERATION_BUDGET + 0.2}\nwhile time.process_time() < until: pass\n"
    )
    report = _run_worker_script(
        monkeypatch,
        delay + "metrics.advance('operation')\n"
        "metrics.advance('verification')\n"
        "metrics.advance('complete')\n"
        "metrics.emit(failure_code=None, counts={}, result={})\n",
    )
    assert_fast_bounded(report)
    assert report.phase == "complete"
    assert report.failure_code is None
    metric = "elapsed_seconds" if clock == "wall" else "cpu_seconds"
    assert OPERATION_BUDGET < report.phase_metrics["startup"][metric] < STARTUP_BUDGET
    assert report.phase_metrics["operation"][metric] < OPERATION_BUDGET


@pytest.mark.parametrize("clock", ["wall", "cpu"])
def test_fast_startup_then_slow_operation_fails(monkeypatch, clock):
    import tests.bounded_algorithm_helpers as helpers

    if clock == "cpu":
        # Separate CPU enforcement from the parent's wall watchdog in this sensitivity case.
        # The child keeps its own, unpatched budgets.
        monkeypatch.setattr(
            helpers,
            "PHASE_BUDGETS",
            {**PHASE_BUDGETS, "operation": 2 * OPERATION_BUDGET},
        )
    delay = (
        f"time.sleep({OPERATION_BUDGET + 1})\n"
        if clock == "wall"
        else f"until = time.process_time() + {OPERATION_BUDGET + 1}\nwhile time.process_time() < until: pass\n"
    )
    report = _run_worker_script(
        monkeypatch,
        "metrics.advance('operation')\n" + delay + "metrics.advance('verification')\n"
        "metrics.advance('complete')\n"
        "metrics.emit(failure_code=None, counts={}, result={})\n",
    )
    assert report.timed_out is True
    assert report.failure_code == "watchdog_timeout"
    assert report.phase == "operation"
    assert report.phase_metrics["startup"]["elapsed_seconds"] < OPERATION_BUDGET
    if clock == "cpu":
        # The child's CPU timer kills it; on a loaded host that much CPU takes longer on the wall
        # clock (17.4 s for 15 s on a loaded CI runner), so only the parent's wall watchdog bounds it.
        assert OPERATION_BUDGET <= report.cpu_seconds < OPERATION_BUDGET + 1
        assert OPERATION_BUDGET <= report.elapsed_seconds < 2 * OPERATION_BUDGET
    else:
        assert OPERATION_BUDGET <= report.elapsed_seconds < OPERATION_BUDGET + 1
    with pytest.raises(AssertionError):
        assert_fast_bounded(report)


@pytest.mark.security_foundation
@pytest.mark.parametrize(
    "case",
    [
        "health_csv",
        "health_apple_mixed",
        "health_fitbit_steps",
        "health_fitbit_mixed",
        "health_apple_bp",
        "health_google_fit",
        "health_libreview",
        "health_dexcom",
        "health_fitbit",
        "health_garmin",
        "health_unmatched_bp",
    ],
)
def test_every_health_branch_spends_one_sample_budget(case):
    report = run_case(case, size=20_001)
    assert_fast_bounded(report)
    assert report.failure_code is None
    assert report.counts["samples"] <= 20_000
    assert report.counts["retained_rows"] <= 20_000
    assert report.counts["pending_bp"] <= 20_000
    assert report.result["parse_limit_reached"] and report.result["has_tail_warning"]


@pytest.mark.security_foundation
@pytest.mark.parametrize(
    "case,size,code",
    [
        ("health_columns", 257, "input_limit_exceeded"),
        ("health_cell", 65537, "input_limit_exceeded"),
        ("health_row", 1048577, "input_limit_exceeded"),
        ("health_json_depth", 65, "input_limit_exceeded"),
        ("health_xml_depth", 65, "input_limit_exceeded"),
        ("health_xml_text", 1048577, "input_limit_exceeded"),
        ("health_zip_codec", 1, "invalid_archive"),
        ("health_zip_expansion", 1024**2 + 1, "input_limit_exceeded"),
    ],
)
def test_health_budget_structural_refusal_is_atomic(case, size, code):
    report = run_case(case, size=size)
    assert_fast_bounded(report)
    assert report.failure_code == code
    assert report.counts["samples"] == 0


@pytest.mark.security_foundation
@pytest.mark.parametrize("size", [1, 2])
def test_health_chunk_retention_streams_selected_member(size):
    report = run_case("health_chunk_retention", size=size)
    assert_fast_bounded(report)
    assert report.failure_code is None and report.counts["samples"] == 1
    assert report.result["value"] == 80
    assert report.counts["joined_member_bytes"] == 0
    assert report.counts["max_sniff_bytes"] <= 65536
    assert report.counts["max_xml_token_bytes"] <= 1048576


@pytest.mark.security_foundation
@pytest.mark.parametrize(
    "case,size,code",
    [
        ("extract_repeated_line", 2000, None),
        ("extract_numeric_line", 64000, None),
        ("extract_respiratory_suffix", 4000, None),
        ("extract_many_lines", 4 * 1024**2, None),
        ("extract_candidate_flood", 2001, "input_limit_exceeded"),
        ("extract_merge_flood", 2000, "input_limit_exceeded"),
        ("extract_unclosed_html", 65536, None),
        ("extract_cda_depth", 65, "input_limit_exceeded"),
        ("extract_second_reader_rows", 2001, None),
        ("extract_second_reader_bytes", 2001, None),
        ("extract_legacy_rows", 2001, None),
        ("extract_legacy_bytes", 2001, None),
        ("extract_second_reader_context", 2000, None),
        ("extract_second_reader_absent_context", 4 * 1024**2, None),
        ("voice_journal_suffix", 15000, None),
        ("voice_numeric_flood", 16000, None),
        ("voice_long_digits", 500, None),
        ("voice_nonfinite", 1, None),
        ("voice_spoken_overflow", 2000, None),
        ("voice_hypotheses", 6, None),
    ],
)
def test_candidate_voice_algorithm_budgets(case, size, code, record_property):
    from dataclasses import asdict

    report = run_case(case, size=size)
    record_property("algorithm_report", asdict(report))
    assert_fast_bounded(report)
    assert report.failure_code == code
    assert report.counts["unsafe_numeric_conversions"] == 0
    assert report.counts["combined_candidates"] <= 2000
    assert report.counts["optional_merge_allocations"] <= 2000
    if case == "extract_repeated_line":
        assert report.counts["context_builds"] == 1
        assert report.counts["date_searches"] == 1
        assert report.counts["qualifier_searches"] == 1
    if case == "extract_respiratory_suffix":
        assert report.counts["combined_candidates"] == 0
    if case.endswith(("rows", "bytes")):
        assert report.counts["optional_json_loads"] == 0
        assert report.counts["optional_candidate_dataclasses"] == 0
        assert report.counts["optional_merge_allocations"] == 0
        assert report.result["optional_discarded"]
        assert report.result["deterministic_preserved"]
    if case == "extract_second_reader_absent_context":
        assert report.result["absent_context_preserved"]
        assert report.counts["combined_candidates"] == 2000
    if case == "extract_second_reader_context":
        assert report.counts["source_line_full_scans"] == 0
        assert report.counts["text_index_builds"] == 1
        assert report.result["provenance_golden_matches"]
    if case in ("voice_long_digits", "voice_nonfinite", "voice_spoken_overflow"):
        assert report.result["reason"] == "unavailable"
        assert report.counts["loggable_actions"] == 0
    if case == "voice_hypotheses":
        assert report.counts["parsed_hypotheses"] == 1
        assert report.result["negation_preserved"]
