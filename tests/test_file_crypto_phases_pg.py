"""Real PostgreSQL witnesses for scanning and parsing's short crypto phases."""

import pytest

from tests.file_crypto_phase_cases import (
    PARSE_PREPARATION_CASES,
    SCAN_PREPARATION_CASES,
    run_file_phase_rotation_race,
    run_legacy_parse_job,
    run_parked_document_preparation,
    run_parked_scan,
)

pytestmark = [
    pytest.mark.pg,
    pytest.mark.pg_race,
    pytest.mark.usefixtures("configured_parser_client"),
]


@pytest.mark.parametrize("rotate", [False, True])
async def test_legacy_parse_job_releases_crypto_and_target_rows(pg_race, monkeypatch, rotate):
    result = await run_legacy_parse_job(pg_race, monkeypatch, rotate=rotate)
    assert result.status == "parsed"
    assert result.parser_calls == (2 if rotate else 1)
    assert result.lock_available_during_prepare
    assert result.target_row_available_during_prepare
    assert result.audit_committed_before_prepare
    assert result.current_key_readable
    assert result.parse_audit_count == 1
    assert result.reindex_jobs == 1


@pytest.mark.parametrize("kind", ["document", "member_photo", "document_parse"])
@pytest.mark.parametrize("phase", ["read", "apply"])
@pytest.mark.parametrize("first", ["operation", "rotation"])
@pytest.mark.parametrize("outcome", ["commit", "rollback"])
async def test_short_file_phases_serialize_with_rotation(
    pg_race, monkeypatch, kind, phase, first, outcome
):
    result = await run_file_phase_rotation_race(
        pg_race, monkeypatch, kind=kind, phase=phase, first=first, outcome=outcome
    )
    assert len({result.operation_pid, result.rotation_pid, result.observer_pid}) == 3
    assert result.blocking_edge_seen
    assert result.current_key_readable
    if phase == "read":
        expected = (
            None
            if first == "operation" and outcome == "rollback"
            else 2
            if first == "rotation" and outcome == "commit"
            else 1
        )
        assert result.snapshot_generation == expected
    else:
        assert result.stale_result_applied is False


@pytest.mark.parametrize("kind,change,verdict", SCAN_PREPARATION_CASES)
async def test_parked_scanner_releases_locks_and_fences_all_verdicts(
    pg_race, monkeypatch, kind, change, verdict
):
    result = await run_parked_scan(pg_race, monkeypatch, kind=kind, change=change, verdict=verdict)
    assert result.lock_available_during_prepare
    assert result.target_row_available_during_prepare
    assert result.audit_committed_before_prepare
    assert result.fresh_key_used
    assert not result.stale_result_applied
    assert result.partial_rows == 0


@pytest.mark.parametrize("seam,change,fail", PARSE_PREPARATION_CASES)
async def test_parked_parser_ocr_and_second_reader_fence_sources_and_claims(
    pg_race, monkeypatch, seam, change, fail
):
    result = await run_parked_document_preparation(
        pg_race, monkeypatch, seam=seam, change=change, fail=fail
    )
    assert result.lock_available_during_prepare
    assert result.target_row_available_during_prepare
    assert result.audit_committed_before_prepare
    assert result.fresh_key_used
    assert not result.stale_result_applied
    assert result.partial_rows == 0
    if change == "rotation":
        assert result.provider_calls >= 2
