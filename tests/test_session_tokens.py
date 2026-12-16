"""Prepare compatibility and the strict future decoder boundary (no HTTP cutover)."""

import json
from datetime import UTC, datetime, timedelta
from itertools import combinations
from uuid import uuid4

import jwt
import pytest

from app.security import tokens
from tests.auth_settings import EPOCHS

KINDS = ["access", "refresh", "reset", "twofa", "sse"]
REGIONAL = ("iss", "aud", "av")
PRESENCE = [c for n in range(4) for c in combinations(REGIONAL, n)]


def payload(settings, kind="access", realm="user"):
    now = int(datetime.now(UTC).timestamp())
    return {
        "sub": str(uuid4()),
        "type": kind,
        "realm": realm,
        "iat": now,
        "exp": now + 300,
        "iss": getattr(settings, f"auth_{realm}_issuer"),
        "aud": getattr(settings, f"auth_{realm}_audience"),
        "av": str(settings.auth_deployment_epoch),
        "sid": str(uuid4()),
        **({"did": str(uuid4()), "de": 0} if realm == "user" else {}),
        # Enforce mode: a typed account version on every type, plus ceremony bindings.
        "tv": 0,
        **({"jti": uuid4().hex} if kind in ("twofa", "reset") else {}),
        # The reset address binding is the full 64-hex SHA-256 digest.
        **({"pwf": "fixture-password-fp", "em": "e" * 64} if kind == "reset" else {}),
    }


def sign(settings, data):
    # Bypass the minting API AND PyJWT.encode's newer issuer-type guard so signed
    # hostile payloads actually reach our decoder, including iss=null/list/number.
    return jwt.api_jws.encode(
        json.dumps(data).encode(),
        settings.jwt_secret.get_secret_value(),
        algorithm=settings.jwt_algorithm,
    )


@pytest.mark.parametrize("realm", ["user", "admin"])
@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("present", PRESENCE)
@pytest.mark.parametrize("mode", ["prepare", "enforce"])
def test_exact_regional_presence_matrix(token_settings, realm, kind, present, mode):
    token_settings.session_mode = mode
    data = payload(token_settings, kind, realm)
    for claim in set(REGIONAL) - set(present):
        data.pop(claim)
    raw = sign(token_settings, data)
    if mode == "enforce" and len(present) != 3:
        with pytest.raises(jwt.InvalidTokenError):
            tokens.decode_token(raw, expected_type=kind, expected_realm=realm)
    else:
        assert tokens.decode_token(raw, expected_type=kind, expected_realm=realm)["type"] == kind


@pytest.mark.parametrize("realm", ["user", "admin"])
@pytest.mark.parametrize("mode", ["prepare", "enforce"])
@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("claim", REGIONAL)
@pytest.mark.parametrize("bad", [None, 123, True, [], ["*"], "*", "foreign"])
def test_present_regional_claims_are_always_exact(token_settings, realm, mode, kind, claim, bad):
    token_settings.session_mode = mode
    data = payload(token_settings, kind, realm)
    data[claim] = bad
    with pytest.raises(jwt.InvalidTokenError):
        tokens.decode_token(
            sign(token_settings, data), expected_type=kind, expected_realm=realm, verify_exp=False
        )


@pytest.mark.parametrize("source", ["eu", "us"])
@pytest.mark.parametrize("realm", ["user", "admin"])
@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("claim", REGIONAL)
def test_reciprocal_region_refusal_with_identical_keys(token_settings, source, realm, kind, claim):
    # Keep the principal/device UUIDs and signing key identical; change one binding only.
    target = "us" if source == "eu" else "eu"
    for r in ("user", "admin"):
        setattr(token_settings, f"auth_{r}_issuer", f"https://app.{target}.dossiermd.com")
        setattr(token_settings, f"auth_{r}_audience", f"dossiermd:{target}:{r}")
    token_settings.auth_deployment_epoch = EPOCHS[target]
    data = payload(token_settings, kind, realm)
    data[claim] = {
        "iss": f"https://app.{source}.dossiermd.com",
        "aud": f"dossiermd:{source}:{realm}",
        "av": str(EPOCHS[source]),
    }[claim]
    with pytest.raises(jwt.InvalidTokenError):
        tokens.decode_token(sign(token_settings, data), expected_type=kind, expected_realm=realm)


@pytest.mark.parametrize("mode", ["prepare", "enforce"])
@pytest.mark.parametrize(
    "claim,bad",
    [
        ("sub", None),
        ("sub", "invalid"),
        ("sub", 7),
        ("sid", None),
        ("sid", "invalid"),
        ("sid", 7),
        ("did", None),
        ("did", "invalid"),
        ("did", 7),
        ("de", None),
        ("de", -1),
        ("de", True),
        ("de", "0"),
        ("de", 0.5),
        ("iat", None),
        ("iat", True),
        ("iat", "1"),
        ("exp", None),
        ("exp", True),
        ("exp", "1"),
        ("exp", float("inf")),
        ("exp", float("nan")),
        ("realm", None),
        ("realm", "admin"),
        ("realm", []),
        ("type", None),
        ("type", "refresh"),
        ("type", []),
    ],
)
def test_malformed_owned_claims_refused_even_without_exp_check(token_settings, mode, claim, bad):
    token_settings.session_mode = mode
    data = payload(token_settings)
    data[claim] = bad
    with pytest.raises(jwt.InvalidTokenError):
        tokens.decode_token(sign(token_settings, data), expected_type="access", verify_exp=False)


@pytest.mark.parametrize("claim", ["sub", "iat", "exp", "type"])
def test_mandatory_claims_cannot_be_missing(token_settings, claim):
    data = payload(token_settings)
    data.pop(claim)
    with pytest.raises(jwt.InvalidTokenError):
        tokens.decode_token(sign(token_settings, data), expected_type="access", verify_exp=False)


@pytest.mark.parametrize("mode", ["prepare", "enforce"])
@pytest.mark.parametrize("realm", ["user", "admin"])
def test_historical_realm_default_only_in_prepare_user(token_settings, mode, realm):
    token_settings.session_mode = mode
    data = payload(token_settings, realm=realm)
    data.pop("realm")
    if mode == "prepare" and realm == "user":
        tokens.decode_token(sign(token_settings, data), expected_type="access")
    else:
        with pytest.raises(jwt.InvalidTokenError):
            tokens.decode_token(
                sign(token_settings, data), expected_type="access", expected_realm=realm
            )


@pytest.mark.parametrize("kind", ["access", "refresh"])
@pytest.mark.parametrize("claim", ["sid", "did", "de"])
def test_legacy_bindings_optional_in_prepare_required_for_enforced_access(
    token_settings, kind, claim
):
    data = payload(token_settings, kind)
    data.pop(claim)
    tokens.decode_token(sign(token_settings, data), expected_type=kind)
    token_settings.session_mode = "enforce"
    if kind == "access":
        with pytest.raises(jwt.InvalidTokenError):
            tokens.decode_token(sign(token_settings, data), expected_type=kind)


@pytest.mark.parametrize("kind", ["reset", "twofa"])
def test_enforced_ceremonies_need_no_session(token_settings, kind):
    token_settings.session_mode = "enforce"
    data = payload(token_settings, kind)
    for key in ("sid", "did", "de"):
        data.pop(key)
    tokens.decode_token(sign(token_settings, data), expected_type=kind)


@pytest.mark.parametrize("claim", ["did", "de"])
def test_admin_never_accepts_patient_device_claims(token_settings, claim):
    data = payload(token_settings, realm="admin")
    data[claim] = str(uuid4()) if claim == "did" else 0
    with pytest.raises(jwt.InvalidTokenError):
        tokens.decode_token(
            sign(token_settings, data), expected_type="access", expected_realm="admin"
        )


@pytest.mark.parametrize(
    "key", ["iss", "aud", "av", "sub", "iat", "exp", "type", "sid", "did", "de", "tv"]
)
def test_reserved_extra_cannot_override_owned_claims(token_settings, key):
    with pytest.raises(ValueError):
        tokens.create_token(str(uuid4()), "access", token_version=0, **{key: "override"})


@pytest.mark.parametrize("realm", ["user", "admin"])
@pytest.mark.parametrize("kind", KINDS)
def test_new_prepare_tokens_decode_with_previous_release(token_settings, realm, kind):
    raw = tokens.create_token(str(uuid4()), kind, token_version=0, realm=realm)
    # EXACT older decoder call: adding aud would cause InvalidAudienceError on rollback.
    data = jwt.decode(
        raw,
        token_settings.jwt_secret.get_secret_value(),
        algorithms=[token_settings.jwt_algorithm],
        options={"verify_exp": True},
    )
    assert "aud" not in data
    assert data["iss"] == getattr(token_settings, f"auth_{realm}_issuer")
    assert data["av"] == str(EPOCHS["eu"])
    assert data["realm"] == realm


def test_trusted_bindings_and_nonreserved_flow_claims(token_settings):
    sid, did = uuid4(), uuid4()
    raw = tokens.create_token(
        str(uuid4()),
        "access",
        bindings=tokens.TokenBindings(sid, did, 3),
        token_version=4,
        pw="fingerprint",
        email="email-fingerprint",
        factor="factor",
    )
    data = tokens.decode_token(raw, expected_type="access")
    assert (data["sid"], data["did"], data["de"]) == (str(sid), str(did), 3)
    assert (data["tv"], data["pw"], data["email"], data["factor"]) == (
        4,
        "fingerprint",
        "email-fingerprint",
        "factor",
    )
    token_settings.session_mode = "enforce"
    data = tokens.decode_token(
        tokens.create_token(str(uuid4()), "twofa", token_version=4), expected_type="twofa"
    )
    assert data["aud"] == token_settings.auth_user_audience and data["jti"]


@pytest.mark.parametrize(
    "bindings",
    [
        {"session_id": "bad"},
        {"device_id": "bad"},
        {"device_epoch": True},
        {"device_epoch": -1},
        {"device_epoch": 1.5},
    ],
)
def test_typed_bindings_validate_runtime_values(token_settings, bindings):
    with pytest.raises(ValueError):
        tokens.create_token(
            str(uuid4()), "access", token_version=0, bindings=tokens.TokenBindings(**bindings)
        )


def test_exp_time_is_the_only_bypass(token_settings):
    data = payload(token_settings, "refresh")
    data["exp"] = int((datetime.now(UTC) - timedelta(days=1)).timestamp())
    raw = sign(token_settings, data)
    with pytest.raises(jwt.ExpiredSignatureError):
        tokens.decode_token(raw, expected_type="refresh")
    tokens.decode_token(raw, expected_type="refresh", verify_exp=False)
    data["iat"] = int((datetime.now(UTC) + timedelta(days=1)).timestamp())
    with pytest.raises(jwt.InvalidTokenError):
        tokens.decode_token(sign(token_settings, data), expected_type="refresh", verify_exp=False)


def test_restore_epoch_rejects_bound_tokens_but_cannot_identify_claimless_history(token_settings):
    data = payload(token_settings, "refresh")
    raw = sign(token_settings, data)
    token_settings.auth_deployment_epoch = uuid4()
    with pytest.raises(jwt.InvalidTokenError):
        tokens.decode_token(raw, expected_type="refresh", verify_exp=False)
    for key in REGIONAL:
        data.pop(key)
    tokens.decode_token(sign(token_settings, data), expected_type="refresh")


@pytest.mark.parametrize("mode", ["prepare", "enforce"])
@pytest.mark.parametrize("realm", ["user", "admin"])
def test_matching_audience_list_and_noncanonical_epoch_are_refused(token_settings, mode, realm):
    token_settings.session_mode = mode
    for claim, bad in (
        ("aud", [getattr(token_settings, f"auth_{realm}_audience")]),
        ("aud", [getattr(token_settings, f"auth_{realm}_audience"), "foreign"]),
        ("av", str(token_settings.auth_deployment_epoch).upper()),
    ):
        data = payload(token_settings, realm=realm)
        data[claim] = bad
        with pytest.raises(jwt.InvalidTokenError):
            tokens.decode_token(
                sign(token_settings, data), expected_type="access", expected_realm=realm
            )


@pytest.mark.parametrize("mode", ["prepare", "enforce"])
@pytest.mark.parametrize("bad", ["signature", "algorithm", "unsigned"])
def test_signature_and_configured_algorithm_are_mandatory(token_settings, mode, bad):
    token_settings.session_mode = mode
    algorithm = {"signature": "HS256", "algorithm": "HS384", "unsigned": "none"}[bad]
    key = (
        None
        if bad == "unsigned"
        else (
            "another-fictional-test-key-with-at-least-32-bytes"
            if bad == "signature"
            else token_settings.jwt_secret.get_secret_value()
        )
    )
    raw = jwt.encode(payload(token_settings), key, algorithm=algorithm)
    with pytest.raises(jwt.InvalidTokenError):
        tokens.decode_token(raw, expected_type="access", verify_exp=False)


def test_enforced_admin_access_requires_session_id(token_settings):
    token_settings.session_mode = "enforce"
    data = payload(token_settings, realm="admin")
    data.pop("sid")
    with pytest.raises(jwt.InvalidTokenError):
        tokens.decode_token(
            sign(token_settings, data), expected_type="access", expected_realm="admin"
        )


@pytest.mark.parametrize(
    "realm,kind,subject",
    [
        ("unknown", "access", "15d60328-7841-42e3-bfec-eb4682be18d3"),
        ("user", "unknown", "15d60328-7841-42e3-bfec-eb4682be18d3"),
        ("user", "access", "invalid"),
    ],
)
def test_minting_rejects_invalid_explicit_authority(token_settings, realm, kind, subject):
    with pytest.raises(ValueError):
        tokens.create_token(subject, kind, token_version=0, realm=realm)


def test_challenge_flow_extras_survive_and_jti_is_fresh_by_default(token_settings):
    subject = str(uuid4())
    challenge = tokens.create_token(
        subject, "twofa", token_version=2, jti="caller-operation", factor="bound"
    )
    data = tokens.decode_token(challenge, expected_type="twofa")
    assert (data["tv"], data["jti"], data["factor"]) == (2, "caller-operation", "bound")
    first = tokens.decode_token(
        tokens.create_token(subject, "twofa", token_version=0), expected_type="twofa"
    )
    second = tokens.decode_token(
        tokens.create_token(subject, "twofa", token_version=0), expected_type="twofa"
    )
    assert first["jti"] != second["jti"]


# --- Typed account version, no enforced refresh JWT, strict ceremonies ---


def test_token_version_is_a_required_typed_keyword(token_settings):
    subject = str(uuid4())
    with pytest.raises(TypeError):
        tokens.create_token(subject, "access")  # type: ignore[call-arg]
    for bad in (True, -1, "0", 1.0, None):
        with pytest.raises(ValueError):
            tokens.create_token(subject, "access", token_version=bad)  # type: ignore[arg-type]
    assert (
        tokens.decode_token(
            tokens.create_token(subject, "access", token_version=7), expected_type="access"
        )["tv"]
        == 7
    )


@pytest.mark.parametrize("realm", ["user", "admin"])
def test_enforce_never_mints_a_refresh_jwt(token_settings, realm):
    token_settings.session_mode = "enforce"
    with pytest.raises(ValueError, match="enforce never mints refresh JWTs"):
        tokens.create_token(str(uuid4()), "refresh", token_version=0, realm=realm)
    token_settings.session_mode = "prepare"
    assert tokens.create_token(str(uuid4()), "refresh", token_version=0, realm=realm)


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("bad", ["missing", None, True, False, "0", -1, 0.0, [0]])
def test_enforce_requires_a_typed_account_version(token_settings, kind, bad):
    data = payload(token_settings, kind)
    if bad == "missing":
        data.pop("tv")
    else:
        data["tv"] = bad
    raw = sign(token_settings, data)
    token_settings.session_mode = "enforce"
    with pytest.raises(jwt.InvalidTokenError):
        tokens.decode_token(raw, expected_type=kind, verify_exp=False)
    if bad == "missing":
        # Prepare keeps historical semantics until the coordinated cutover.
        token_settings.session_mode = "prepare"
        tokens.decode_token(raw, expected_type=kind, verify_exp=False)


@pytest.mark.parametrize(
    "kind,claim", [("twofa", "jti"), ("reset", "jti"), ("reset", "pwf"), ("reset", "em")]
)
@pytest.mark.parametrize("bad", ["missing", "", None, 7])
def test_enforce_requires_ceremony_bindings(token_settings, kind, claim, bad):
    token_settings.session_mode = "enforce"
    data = payload(token_settings, kind)
    if bad == "missing":
        data.pop(claim)
    else:
        data[claim] = bad
    with pytest.raises(jwt.InvalidTokenError):
        tokens.decode_token(sign(token_settings, data), expected_type=kind)


def test_explicit_lifetime_is_access_only_and_positive(token_settings):
    subject = str(uuid4())
    for kind in ("refresh", "reset", "twofa", "sse"):
        with pytest.raises(ValueError):
            tokens.create_token(subject, kind, token_version=0, ttl_seconds=60)
    for bad in (0, -5, True, 1.5):
        with pytest.raises(ValueError):
            tokens.create_token(subject, "access", token_version=0, ttl_seconds=bad)
    data = tokens.decode_token(
        tokens.create_token(subject, "access", token_version=0, ttl_seconds=1200),
        expected_type="access",
    )
    assert data["exp"] - data["iat"] == 1200
