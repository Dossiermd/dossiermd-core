"""Feature-flag targeting on the COUNTRY dimension.

Two gaps were recorded here while the country-availability gate was
being built: no test covered a `deny.countries` rule, nor empty-string-vs-NULL country
in evaluation, and `FlagTargets.countries` accepted any string — so an operator could
save `allow.countries: ["ZZ"]` on a flag and get a rule that silently never matched.
Both are closed now; this file is what keeps them closed.

Two rules are essential rather than cosmetic:

* **deny beats allow** on this dimension exactly as it does on users/families — the
  precedence operators already know, and the same one the availability policy uses;
* **validation is asymmetric on purpose** — strict on write, tolerant on read. The
  console's flag list rebuilds stored rules through `FeatureFlagRules.model_validate`
  (`app/api/admin.py`), so rejecting a bad code on the read path would turn a flag
  saved before this validation existed into a 500 on the list endpoint.
"""

from __future__ import annotations

import uuid

import pydantic
import pytest

from app.models.feature_flag import FeatureFlag
from app.schemas import (
    FeatureFlagCreate,
    FeatureFlagRules,
    FeatureFlagRulesIn,
    FeatureFlagUpdate,
    FlagTargets,
    FlagTargetsIn,
)
from app.services.feature_flags import evaluate_flag

USER = uuid.uuid4()
FAMILY = uuid.uuid4()


def _flag(rules: dict, *, default_enabled: bool = True) -> FeatureFlag:
    return FeatureFlag(key="demo", description="", default_enabled=default_enabled, rules=rules)


def _resolve(rules: dict, country: str | None, *, default_enabled: bool = True) -> bool:
    return evaluate_flag(
        _flag(rules, default_enabled=default_enabled),
        user_id=USER,
        family_ids=[FAMILY],
        country=country,
    )


# --- deny.countries --------------------------------------------------------------


def test_deny_country_turns_a_default_on_flag_off():
    assert _resolve({"deny": {"countries": ["RU"]}}, "RU") is False


def test_deny_country_leaves_an_unlisted_country_alone():
    assert _resolve({"deny": {"countries": ["RU"]}}, "GB") is True


def test_deny_country_matches_case_insensitively():
    """Stored codes are upper-cased on write; a subject's country may not be."""
    assert _resolve({"deny": {"countries": ["RU"]}}, "ru") is False


def test_deny_beats_allow_on_the_country_dimension():
    """The same precedence as users/families — and as the availability policy."""
    rules = {"allow": {"countries": ["GB"]}, "deny": {"countries": ["GB"]}}
    assert _resolve(rules, "GB") is False


def test_deny_country_beats_an_allow_match_on_another_dimension():
    """A denied country overrides being explicitly allowed by user id."""
    rules = {"allow": {"users": [str(USER)]}, "deny": {"countries": ["RU"]}}
    assert _resolve(rules, "RU") is False


# --- allow.countries (allowlist mode) --------------------------------------------


def test_allow_country_makes_the_flag_allowlist_only():
    rules = {"allow": {"countries": ["GB", "IE"]}}
    assert _resolve(rules, "IE") is True
    assert _resolve(rules, "BR") is False


def test_allow_country_overrides_a_default_off_flag():
    rules = {"allow": {"countries": ["GB"]}}
    assert _resolve(rules, "GB", default_enabled=False) is True


# --- the empty-string vs NULL country case ---------------------------------------


@pytest.mark.parametrize("country", [None, "", "   "])
def test_a_subject_with_no_country_matches_no_country_rule(country):
    """`_matches` guards on truthiness, so "" and None behave identically.

    Neither is denied by a deny list, and neither satisfies an allow list — so a user
    who has not set a country is unaffected by a deny rule and excluded by an allow
    rule. Pinned because the two spellings reaching different answers would be a
    silent, per-user targeting bug.
    """
    assert _resolve({"deny": {"countries": ["RU"]}}, country) is True
    assert _resolve({"allow": {"countries": ["GB"]}}, country) is False


def test_an_empty_country_is_not_matched_by_an_empty_string_in_the_rule():
    """A blank entry in the list must not become a wildcard matching everyone."""
    assert _resolve({"deny": {"countries": [""]}}, "") is True
    assert _resolve({"deny": {"countries": [""]}}, "GB") is True


# --- write-side validation (strict) ----------------------------------------------


def test_write_shape_rejects_an_unknown_country_code():
    with pytest.raises(pydantic.ValidationError, match="unknown country code"):
        FlagTargetsIn(countries=["ZZ"])


def test_write_shape_rejects_a_country_name():
    with pytest.raises(pydantic.ValidationError):
        FlagTargetsIn(countries=["Germany"])


def test_write_shape_normalises_and_dedupes():
    assert FlagTargetsIn(countries=[" gb ", "de", "GB", ""]).countries == ["GB", "DE"]


@pytest.mark.parametrize("side", ["allow", "deny"])
def test_both_sides_of_the_write_rules_are_validated(side):
    with pytest.raises(pydantic.ValidationError):
        FeatureFlagRulesIn.model_validate({side: {"countries": ["ZZ"]}})


def test_flag_create_and_update_use_the_strict_shape():
    """The operator-facing DTOs, not just the inner type."""
    with pytest.raises(pydantic.ValidationError):
        FeatureFlagCreate(key="demo", rules={"allow": {"countries": ["ZZ"]}})
    with pytest.raises(pydantic.ValidationError):
        FeatureFlagUpdate(rules={"deny": {"countries": ["ZZ"]}})
    ok = FeatureFlagCreate(key="demo", rules={"allow": {"countries": ["gb"]}})
    assert ok.rules is not None and ok.rules.allow.countries == ["GB"]


# --- read-side tolerance (deliberately lenient) ----------------------------------


def test_the_read_shape_still_accepts_a_code_saved_before_validation_existed():
    """Tightening this would 500 the console's flag list on legacy data."""
    assert FlagTargets(countries=["zz"]).countries == ["ZZ"]
    assert FeatureFlagRules.model_validate({"allow": {"countries": ["ZZ"]}}).allow.countries == [
        "ZZ"
    ]


def test_a_legacy_unknown_code_still_evaluates_without_raising():
    """It matches nothing — which is the behaviour that made it worth rejecting on
    write — but it must not break evaluation for everyone else on the flag."""
    rules = {"deny": {"countries": ["ZZ"]}}
    assert _resolve(rules, "GB") is True
    assert _resolve(rules, "ZZ") is False
