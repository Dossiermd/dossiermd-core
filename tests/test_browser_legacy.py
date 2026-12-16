"""Sequential legacy exchange feedback, no concurrency claims."""

import pytest

from tests import test_browser_legacy_pg as cases
from tests.test_sessions_core import LocalHarness


@pytest.mark.parametrize(
    "case",
    [
        cases.test_exchange_keeps_legacy_age_and_does_not_issue_json_refresh,
        cases.test_device_less_exchange_creates_bound_device_and_deleted_sid_is_tombstoned,
        cases.test_legacy_retry_budget_supersession_and_reuse,
    ],
)
async def test_legacy_sequential_feedback(db_session, case):
    await case(LocalHarness(db_session.bind))


@pytest.mark.parametrize(
    "reason",
    [
        "attestation",
        "cutoff",
        "deadline",
        "post_cutoff",
        "expired",
        "type",
        "tv",
        "device",
        "user",
        "realm",
        "region",
        "opaque",
        "algorithm",
        "bool_iat",
        "future_iat",
    ],
)
async def test_legacy_refusals(db_session, reason):
    await cases.test_legacy_refusal_never_creates_or_consumes(LocalHarness(db_session.bind), reason)


@pytest.mark.parametrize("offset", [-1, 0, 1], ids=["before", "at", "after"])
async def test_legacy_deadline(db_session, offset):
    await cases.test_legacy_deadline_enforced_without_mutation(
        LocalHarness(db_session.bind), offset
    )


async def test_exchange_cookie_acknowledgement(db_session):
    await cases.test_exchange_cookie_acknowledges_saved_operation_without_rotation(
        LocalHarness(db_session.bind)
    )


# Session-enforcement sequential feedback (PostgreSQL remains the race authority).


@pytest.mark.parametrize(
    "case",
    [
        cases.test_prepare_device_epoch_exchanges_once,
        cases.test_unattested_migration_means_sign_in_not_retry,
        cases.test_device_less_cut_allows_one_chain_and_its_recorded_retry,
    ],
)
async def test_device_epoch_sequential_feedback(db_session, case):
    await case(LocalHarness(db_session.bind))


@pytest.mark.parametrize(
    "shape,code",
    [
        ("pre_realm", None),
        ("prepare_minted", None),
        ("stale_epoch", "device_revoked"),
        ("bool_epoch", "invalid"),
        ("epoch_without_device", "invalid"),
        ("sid", "invalid"),
        ("foreign_audience", "invalid"),
        ("list_audience", "invalid"),
        ("issued_at_cutoff", "refresh_expired"),
    ],
)
async def test_legacy_claim_shapes(db_session, shape, code):
    await cases.test_historical_claim_shapes(LocalHarness(db_session.bind), shape, code)


@pytest.mark.parametrize("bound", [True, False], ids=["current_epoch", "no_epoch"])
async def test_legacy_flag_gates_tokens_without_device_epoch(db_session, bound):
    await cases.test_legacy_flag_gates_only_tokens_without_a_device_epoch(
        LocalHarness(db_session.bind), bound
    )
