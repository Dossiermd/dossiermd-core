"""Owner gate: real PostgreSQL HTTP/privacy/budget/refusal paths, no SQLite substitution."""

import pytest

from tests import test_measurement_summary_consumers as consumers
from tests import test_measurement_summary_loader as loader

# A report-link mint needs a real review, which binds an enforced session: the
# cases that mint one run under the consumers module's ``enforced_mode`` fixture.
from tests.report_review_cases import (  # noqa: F401 — enforced_mode is a fixture
    enforced_mode,
)

pytestmark = [pytest.mark.pg, pytest.mark.asyncio]


@pytest.mark.parametrize("layout", ["rows", "chunks", "mixed"])
async def test_pg_summary_candidate_budget(pg_client, monkeypatch, layout):
    await loader.test_candidate_cap_refuses_before_any_decryption(pg_client, monkeypatch, layout)


async def test_pg_boundary_chunk_and_foreign_scope(pg_client, monkeypatch):
    await loader.test_overlapping_chunk_budget_and_foreign_scope(pg_client, monkeypatch)


async def test_pg_policy_filters_before_decrypt(pg_client, monkeypatch):
    await loader.test_private_and_foreign_conditions_are_filtered_before_decrypt(
        pg_client, monkeypatch
    )


@pytest.mark.parametrize(
    "condition,high",
    [
        (
            {
                "code_system": "icd10",
                "code": "E10",
                "details": {"clinical_status": "active", "verification_status": "confirmed"},
            },
            10,
        ),
        ({"code_system": "icd10", "code": "E10", "details": {"clinical_status": "resolved"}}, 7.8),
        (
            {"code_system": "icd10", "code": "E10", "details": {"verification_status": "refuted"}},
            7.8,
        ),
    ],
)
async def test_pg_structured_condition_policy(pg_client, caplog, condition, high):
    await loader.test_policy_uses_only_eligible_structured_conditions(
        pg_client, caplog, condition, high
    )


@pytest.mark.usefixtures("enforced_mode")
async def test_pg_public_report_privacy_and_section_refusal(pg_client, monkeypatch):
    await consumers.test_public_report_filters_policy_and_keeps_other_sections_over_cap_before_decrypt(
        pg_client, monkeypatch
    )


@pytest.mark.usefixtures("enforced_mode")
@pytest.mark.parametrize("accepted", [True, False])
@pytest.mark.parametrize("surface", ["report", "public", "egress", "archive"])
async def test_pg_condition_metadata_egress(pg_client, monkeypatch, surface, accepted):
    await consumers.test_condition_policy_metadata_is_owner_only(
        pg_client, monkeypatch, surface, accepted
    )


@pytest.mark.parametrize("budget", [4, 5, 6])
async def test_pg_hub_budget_before_value_and_condition_decryption(pg_client, monkeypatch, budget):
    await consumers.test_hub_budget_charges_conditions_before_decrypt_and_memoises_complete_summary(
        pg_client, monkeypatch, budget
    )


@pytest.mark.parametrize("sparse", [False, True])
async def test_pg_secondary_denominators_and_latest(pg_client, monkeypatch, sparse):
    await consumers.test_secondary_tiles_keep_their_own_denominator_and_latest(
        pg_client, monkeypatch, "app", sparse
    )


@pytest.mark.parametrize("prior_pairs", [0, 3])
async def test_pg_sparse_bp_comparison_denominator(pg_client, prior_pairs):
    await consumers.test_stat_comparison_counts_sparse_bp_pairs_before_sufficiency(
        pg_client, prior_pairs
    )


@pytest.mark.usefixtures("enforced_mode")
@pytest.mark.usefixtures("hub_copies")
@pytest.mark.parametrize(
    ("surface", "accepted"),
    [("share", None), ("share", True), ("share", False), ("print", True), ("print", False)],
)
async def test_pg_public_hub_policy_filters(pg_client, monkeypatch, surface, accepted):
    # PG migrations may already seed this flag. Preserve its state for later gates.
    from sqlalchemy import select

    from app import db
    from app.models.feature_flag import FeatureFlag

    async with db.SessionLocal() as session:
        flag = (
            await session.execute(select(FeatureFlag).where(FeatureFlag.key == "hub_builder"))
        ).scalar_one_or_none()
        saved = (flag.default_enabled, flag.rules) if flag else None

    async def enable_builder(key):
        async with db.SessionLocal() as session:
            flag = (
                await session.execute(select(FeatureFlag).where(FeatureFlag.key == key))
            ).scalar_one_or_none()
            if flag is None:
                session.add(FeatureFlag(key=key, description=key, default_enabled=True, rules={}))
            else:
                flag.default_enabled, flag.rules = True, {}
            await session.commit()

    monkeypatch.setattr(consumers, "enable_flag", enable_builder)
    try:
        if accepted is None:
            await consumers.test_private_and_foreign_conditions_cannot_influence_hub_targets(
                pg_client, monkeypatch, surface
            )
        else:
            await consumers.test_condition_policy_metadata_is_owner_only(
                pg_client, monkeypatch, surface, accepted
            )
    finally:
        async with db.SessionLocal() as session:
            flag = (
                await session.execute(select(FeatureFlag).where(FeatureFlag.key == "hub_builder"))
            ).scalar_one_or_none()
            if flag is not None:
                if saved is None:
                    await session.delete(flag)
                else:
                    flag.default_enabled, flag.rules = saved
                await session.commit()
