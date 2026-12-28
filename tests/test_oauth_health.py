"""Unit tests for the OAuth health connectors (Shape B).

Pure mappers (JSON -> samples) need no network or settings; the flow tests drive the
network functions with an httpx.MockTransport, so no real vendor is contacted.
"""

from __future__ import annotations

import asyncio
import datetime
import json
import uuid

import httpx
import pytest

from app.models.measurement import MetricType
from app.services import oauth_health as oh
from app.services.connector_activity import performed_on
from app.services.health_import import day_stamp
from tests.test_oauth_sync import _creator_user_id


def _by_metric(samples):
    out: dict = {}
    for s in samples:
        out.setdefault(s.metric_type, []).append(s)
    return out


# --- pure mappers --------------------------------------------------------------


def test_map_withings_scales_units_and_pairs_bp():
    body = {
        "body": {
            "measuregrps": [
                {
                    "date": 1709280000,  # 2024-03-01T08:00:00Z
                    "measures": [
                        {"type": 1, "value": 81200, "unit": -3},  # 81.2 kg
                        {"type": 4, "value": 178, "unit": -2},  # 1.78 m -> 178 cm
                        {"type": 11, "value": 62, "unit": 0},  # 62 bpm
                        {"type": 54, "value": 97, "unit": 0},  # 97 %
                        {"type": 10, "value": 122, "unit": 0},  # systolic
                        {"type": 9, "value": 79, "unit": 0},  # diastolic
                        {"type": 6, "value": 182, "unit": -1},  # 18.2 % body fat
                    ],
                }
            ]
        }
    }
    by = _by_metric(oh.map_withings(body))
    assert by[MetricType.weight][0].value == pytest.approx(81.2)
    assert by[MetricType.height][0].value == pytest.approx(178.0)
    assert by[MetricType.height][0].unit == "cm"
    assert by[MetricType.heart_rate][0].value == 62
    assert by[MetricType.oxygen_saturation][0].value == 97
    bp = by[MetricType.blood_pressure][0]
    assert (bp.value, bp.value2, bp.unit) == (122.0, 79.0, "mmHg")
    bf = next(s for s in oh.map_withings(body) if s.custom_metric == "body_fat")
    assert bf.value == pytest.approx(18.2) and bf.unit == "%"


def test_map_withings_skips_an_out_of_range_or_non_int_unit():
    """The exponent comes from vendor JSON. A huge one is skipped,
    never computed as a giant integer on the event loop; a bool or string unit is skipped
    too, and the well-formed measure in the same group still maps."""
    body = {
        "measuregrps": [
            {
                "date": 1709280000,
                "measures": [
                    {"type": 1, "value": 1, "unit": 1_000_000},
                    {"type": 11, "value": 62, "unit": True},
                    {"type": 54, "value": 97, "unit": "-1"},
                    {"type": 4, "value": 1, "unit": 11},
                    {"type": 9, "value": 79, "unit": -11},
                    {"type": 6, "value": 182, "unit": -1},
                ],
            }
        ]
    }
    samples = oh.map_withings(body)
    assert [(s.custom_metric, s.value) for s in samples] == [("body_fat", pytest.approx(18.2))]


def test_map_oura_streams():
    hr = oh.map_oura_heartrate({"data": [{"bpm": 60, "timestamp": "2024-03-01T07:30:00+00:00"}]})
    assert hr[0].metric_type == MetricType.heart_rate and hr[0].value == 60
    act = oh.map_oura_activity({"data": [{"day": "2024-03-01", "steps": 9034}]})
    assert act[0].metric_type == MetricType.steps and act[0].value == 9034
    assert act[0].measured_at == day_stamp(datetime.date(2024, 3, 1))
    spo2 = oh.map_oura_spo2({"data": [{"day": "2024-03-01", "spo2_percentage": {"average": 96.5}}]})
    assert spo2[0].metric_type == MetricType.oxygen_saturation and spo2[0].value == 96.5


def test_map_fitbit_streams():
    w = oh.map_fitbit_weight(
        {"weight": [{"date": "2024-03-01", "time": "08:00:00", "weight": 80.0, "bmi": 24.1}]}
    )
    by = _by_metric(w)
    assert by[MetricType.weight][0].value == 80.0
    assert by[MetricType.bmi][0].value == 24.1
    steps = oh.map_fitbit_steps({"activities-steps": [{"dateTime": "2024-03-01", "value": "9034"}]})
    assert steps[0].metric_type == MetricType.steps and steps[0].value == 9034
    rhr = oh.map_fitbit_rhr(
        {"activities-heart": [{"dateTime": "2024-03-01", "value": {"restingHeartRate": 58}}]}
    )
    # Resting HR is a first-class MetricType now (was other:resting_heart_rate).
    assert rhr[0].metric_type == MetricType.resting_heart_rate and rhr[0].value == 58
    assert rhr[0].custom_metric is None


def test_map_dexcom_records_and_mmol_unit():
    body = {
        "records": [
            {"systemTime": "2024-03-01T08:00:00", "value": 101, "unit": "mg/dL"},
            {"systemTime": "2024-03-01T08:05:00", "value": 5.6, "unit": "mmol/L"},
        ]
    }
    out = oh.map_dexcom(body)
    assert all(s.metric_type == MetricType.blood_glucose for s in out)
    assert out[0].value == 101.0 and out[0].unit == "mg/dL"
    assert out[1].value == 5.6 and out[1].unit == "mmol/L"
    # also accepts the legacy v2 "egvs" key
    assert oh.map_dexcom(
        {"egvs": [{"displayTime": "2024-03-01T08:00:00", "value": 90, "unit": "mg/dL"}]}
    )


# --- signed state + authorize url ----------------------------------------------


def test_state_roundtrip_and_tamper():
    state = oh.sign_state("oura", "fam-1", "mem-1")
    assert oh.verify_state(state, "oura", "fam-1") == ("mem-1", False)
    # A native (custom-scheme) flow round-trips the native flag.
    native_state = oh.sign_state("oura", "fam-1", "mem-1", native=True)
    assert oh.verify_state(native_state, "oura", "fam-1") == ("mem-1", True)
    # wrong provider / family is rejected
    with pytest.raises(oh.OAuthError):
        oh.verify_state(state, "fitbit", "fam-1")
    with pytest.raises(oh.OAuthError):
        oh.verify_state(state, "oura", "fam-2")
    with pytest.raises(oh.OAuthError):
        oh.verify_state("garbage", "oura", "fam-1")


def test_state_expiry_follows_the_module_clock_not_the_wall_clock(monkeypatch):
    """A state is minted and judged on `_now`: a fixed clock in the past must not expire it
    (the suite's frozen 2026-11-01 clock made every OAuth completion fail once the wall clock
    passed that day's 12:30Z), and a clock past the 30 minutes must."""
    start = datetime.datetime(2020, 1, 1, 12, tzinfo=datetime.UTC)
    monkeypatch.setattr(oh, "_now", lambda: start)
    state = oh.sign_state("oura", "fam-1", "mem-1")
    assert oh.verify_state(state, "oura", "fam-1") == ("mem-1", False)
    monkeypatch.setattr(oh, "_now", lambda: start + datetime.timedelta(minutes=29))
    assert oh.verify_state(state, "oura", "fam-1") == ("mem-1", False)
    monkeypatch.setattr(oh, "_now", lambda: start + datetime.timedelta(minutes=31))
    with pytest.raises(oh.OAuthError, match="expired"):
        oh.verify_state(state, "oura", "fam-1")


def test_build_authorize_url(monkeypatch):
    monkeypatch.setattr(oh, "_credentials", lambda p: ("client-123", "secret"))
    url = oh.build_authorize_url("oura", state="STATE")
    assert url.startswith("https://cloud.ouraring.com/oauth/authorize?")
    assert "client_id=client-123" in url
    assert "response_type=code" in url
    assert "state=STATE" in url
    # The web flow uses the SPA callback; the native flow uses the custom scheme.
    assert "integrations%2Fcallback" in url
    native = oh.build_authorize_url("oura", state="STATE", native=True)
    assert "dossiermd%3A%2F%2Foauth-callback" in native
    # dexcom honours the sandbox host
    monkeypatch.setattr(oh.get_settings(), "dexcom_use_sandbox", True, raising=False)


def test_is_enabled(monkeypatch):
    monkeypatch.setattr(oh, "_credentials", lambda p: (None, None))
    assert not oh.is_enabled("oura")
    monkeypatch.setattr(oh, "_credentials", lambda p: ("id", "secret"))
    assert oh.is_enabled("oura")
    assert not oh.is_enabled("unknown")


# --- network flows (httpx.MockTransport) ---------------------------------------


def _client(routes: dict[tuple[str, str], dict]) -> httpx.AsyncClient:
    """Build an AsyncClient that answers canned JSON by (method, url-substring)."""

    def handler(request: httpx.Request) -> httpx.Response:
        for (method, substr), payload in routes.items():
            if request.method == method and substr in str(request.url):
                return httpx.Response(200, json=payload)
        return httpx.Response(404, json={"error": "no route"})

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_exchange_code_fitbit_basic_auth(monkeypatch):
    monkeypatch.setattr(oh, "_credentials", lambda p: ("cid", "csecret"))
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["auth"] = request.headers.get("Authorization", "")
        return httpx.Response(
            200,
            json={
                "access_token": "AT",
                "refresh_token": "RT",
                "expires_in": 3600,
                "scope": "weight",
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        bundle = await oh.exchange_code(client, "fitbit", "the-code")
    assert bundle["access_token"] == "AT" and bundle["refresh_token"] == "RT"
    assert captured["auth"].startswith("Basic ")  # Fitbit uses HTTP Basic on the token call
    # expires_at is in the future
    assert datetime.datetime.fromisoformat(bundle["expires_at"]) > oh._now()


async def test_exchange_code_withings_unwraps_body(monkeypatch):
    monkeypatch.setattr(oh, "_credentials", lambda p: ("cid", "csecret"))
    routes = {
        ("POST", "wbsapi.withings.net/v2/oauth2"): {
            "status": 0,
            "body": {"access_token": "AT", "refresh_token": "RT", "expires_in": 10800},
        }
    }
    async with _client(routes) as client:
        bundle = await oh.exchange_code(client, "withings", "code")
    assert bundle["access_token"] == "AT"


async def test_withings_token_error_raises(monkeypatch):
    monkeypatch.setattr(oh, "_credentials", lambda p: ("cid", "csecret"))
    routes = {("POST", "wbsapi.withings.net"): {"status": 503, "error": "nope"}}
    async with _client(routes) as client:
        with pytest.raises(oh.OAuthError):
            await oh.exchange_code(client, "withings", "code")


# --- strict Polar registration and per-attempt account access -------------------------


async def test_register_polar_user_requires_the_exact_fresh_identity():
    requests: list[httpx.Request] = []
    member_id = uuid.uuid4()

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "polar-user-id": 4242,
                "member-id": str(member_id),
                "registration-date": "2026-09-11T12:00:00Z",
                "first-name": "discarded-private-profile",
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await oh.register_polar_user(
            client,
            "the-access-token",
            member_id,
            expected_provider_user_id="4242",
        )

    assert result == "registered"
    assert len(requests) == 1
    request = requests[0]
    assert request.method == "POST"
    assert str(request.url) == "https://www.polaraccesslink.com/v3/users"
    assert request.headers["Authorization"] == "Bearer the-access-token"
    assert request.headers["Accept"] == "application/json"
    assert request.headers["Accept-Encoding"] == "identity"
    assert request.headers["Content-Type"] == "application/json"
    assert json.loads(request.content) == {"member-id": str(member_id)}


async def test_register_polar_user_409_requires_same_bearer_account_proof():
    requests: list[httpx.Request] = []
    member_id = uuid.uuid4()

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.method == "POST":
            return httpx.Response(409, json={"private": "untrusted refusal"})
        return httpx.Response(
            200,
            json={
                "polar-user-id": 4242,
                "member-id": "historical-member-id-is-allowed-here",
                "birthday": "discarded-private-profile",
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await oh.register_polar_user(
            client, "AT", member_id, expected_provider_user_id=4242
        )

    assert result == "already_registered"
    assert [(request.method, request.url.path) for request in requests] == [
        ("POST", "/v3/users"),
        ("GET", "/v3/users/4242"),
    ]
    assert {request.headers["Authorization"] for request in requests} == {"Bearer AT"}


async def test_register_polar_user_does_not_trust_409_followed_by_204():
    methods: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        methods.append(request.method)
        return httpx.Response(409 if request.method == "POST" else 204)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(oh.PolarAccessError) as caught:
            await oh.register_polar_user(client, "AT", uuid.uuid4(), expected_provider_user_id=4242)

    assert caught.value.code == "connection_user_mismatch"
    assert methods == ["POST", "GET"]


@pytest.mark.parametrize(
    ("response", "expected_code"),
    [
        ({"polar-user-id": 4243, "member-id": "unused"}, "connection_user_mismatch"),
        ({"polar-user-id": 4242, "member-id": str(uuid.uuid4())}, "connection_user_mismatch"),
        ({"member-id": "unused"}, "internal_error"),
        ({"polar-user-id": "4242", "member-id": "unused"}, "internal_error"),
    ],
)
async def test_register_polar_user_rejects_unverified_200_identity(response, expected_code):
    member_id = uuid.uuid4()
    if response.get("member-id") == "unused":
        response["member-id"] = str(member_id)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json=response))
    ) as client:
        with pytest.raises(oh.PolarAccessError) as caught:
            await oh.register_polar_user(client, "AT", member_id, expected_provider_user_id=4242)

    assert caught.value.code == expected_code


@pytest.mark.parametrize(
    "provider_user_id",
    [
        None,
        True,
        False,
        0,
        -1,
        2**63,
        4.0,
        "",
        "04242",
        "+4242",
        "../4242",
        pytest.param("9" * 10_000, id="oversized-decimal"),
    ],
)
async def test_polar_account_id_validation_happens_before_any_request(provider_user_id):
    called = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(oh.PolarAccessError, match="connection_user_mismatch"):
            await oh.verify_polar_user_access(
                client, "AT", expected_provider_user_id=provider_user_id
            )

    assert called is False


@pytest.mark.parametrize("access_token", ["  ", "AT\nsecret", "tøkën"])
async def test_malformed_polar_bearer_is_rejected_before_any_request(access_token):
    called = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(oh.PolarAccessError, match="provider_unauthorized"):
            await oh.verify_polar_user_access(client, access_token, expected_provider_user_id=4242)

    assert called is False


async def test_verify_polar_user_access_returns_only_a_minimal_fact():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/v3/users/4242"
        return httpx.Response(
            200,
            json={
                "polar-user-id": 4242,
                "member-id": "different-historical-member",
                "first-name": "discarded-private-profile",
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await oh.verify_polar_user_access(client, "AT", expected_provider_user_id="4242")

    assert result == "verified"


@pytest.mark.parametrize(
    ("status", "expected_code"),
    [
        (204, "connection_user_mismatch"),
        (302, "internal_error"),
        (400, "internal_error"),
        (401, "provider_unauthorized"),
        (403, "provider_unauthorized"),
        (429, "provider_rate_limited"),
        (500, "transient"),
        (503, "transient"),
    ],
)
async def test_polar_access_statuses_map_to_fixed_safe_codes(status, expected_code):
    requests = 0
    private = "private-response-value"

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal requests
        requests += 1
        return httpx.Response(status, text=private, headers={"Location": "/private"})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), follow_redirects=True
    ) as client:
        with pytest.raises(oh.PolarAccessError) as caught:
            await oh.verify_polar_user_access(
                client, "private-token", expected_provider_user_id=4242
            )

    assert caught.value.code == expected_code
    assert str(caught.value) == expected_code
    assert caught.value.retry_after_seconds is None
    assert private not in str(caught.value)
    assert "private-token" not in str(caught.value)
    assert requests == 1


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("17", 17),
        ("0", 0),
        (str(7 * 24 * 60 * 60), 6 * 60 * 60),
        ("1.5", None),
        ("", None),
        pytest.param("9" * 10_000, None, id="oversized-decimal"),
    ],
)
async def test_polar_rate_limit_retry_after_is_safely_parsed_and_bounded(header, expected):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"Retry-After": header})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(oh.PolarAccessError) as caught:
            await oh.verify_polar_user_access(client, "AT", expected_provider_user_id=4242)

    assert caught.value.code == "provider_rate_limited"
    assert caught.value.retry_after_seconds == expected


@pytest.mark.parametrize(
    ("exception", "expected_code"),
    [
        (httpx.ReadTimeout("private timeout"), "timeout"),
        (httpx.ConnectError("private host"), "transient"),
    ],
)
async def test_polar_transport_failures_map_to_fixed_safe_codes(exception, expected_code):
    def handler(request: httpx.Request) -> httpx.Response:
        raise exception

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(oh.PolarAccessError) as caught:
            await oh.verify_polar_user_access(
                client, "private-token", expected_provider_user_id=4242
            )

    assert caught.value.code == expected_code
    assert str(caught.value) == expected_code
    assert "private" not in str(caught.value)


async def test_polar_access_cancellation_propagates():
    def handler(request: httpx.Request) -> httpx.Response:
        raise asyncio.CancelledError

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(asyncio.CancelledError):
            await oh.verify_polar_user_access(client, "AT", expected_provider_user_id=4242)


@pytest.mark.parametrize(
    "content",
    [
        b"not-json",
        b'{"polar-user-id":4242,"polar-user-id":4242,"member-id":"m"}',
        b"{" + b'"private":"' + b"x" * (1024 * 1024) + b'"}',
    ],
)
async def test_polar_access_rejects_malformed_duplicate_or_oversized_json(content):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=content)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(oh.PolarAccessError, match="internal_error"):
            await oh.verify_polar_user_access(client, "AT", expected_provider_user_id=4242)


async def test_polar_access_maps_excessive_json_nesting_to_the_fixed_contract_error():
    body = b"[" * 50_000 + b"0" + b"]" * 50_000

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, content=body))
    ) as client:
        with pytest.raises(oh.PolarAccessError) as caught:
            await oh.verify_polar_user_access(client, "AT", expected_provider_user_id=4242)

    assert caught.value.code == "internal_error"
    assert str(caught.value) == "internal_error"


async def test_refresh_keeps_old_refresh_token_when_absent(monkeypatch):
    monkeypatch.setattr(oh, "_credentials", lambda p: ("cid", "csecret"))
    routes = {("POST", "api.ouraring.com/oauth/token"): {"access_token": "AT2", "expires_in": 3600}}
    async with _client(routes) as client:
        bundle = await oh.refresh_tokens(client, "oura", "OLD_RT")
    assert bundle["access_token"] == "AT2" and bundle["refresh_token"] == "OLD_RT"


async def test_refresh_keeps_x_user_id_when_response_omits_it(monkeypatch):
    """Polar registration still needs its account identity
    after a token refresh omits x_user_id."""
    monkeypatch.setattr(oh, "_credentials", lambda p: ("cid", "csecret"))
    routes = {("POST", "polarremote.com"): {"access_token": "AT2", "expires_in": 3600}}
    async with _client(routes) as client:
        bundle = await oh.refresh_tokens(client, "polar", "OLD_RT", x_user_id="999")
    assert bundle["access_token"] == "AT2"
    assert bundle["x_user_id"] == "999"


def test_the_bundle_names_the_vendor_account_under_one_key():
    for named in ({"x_user_id": 7}, {"userid": "7"}, {"user_id": "7"}):
        assert str(oh._bundle({"access_token": "AT", **named})["x_user_id"]) == "7"
    assert oh._bundle({"access_token": "AT"})["x_user_id"] is None


async def test_refresh_prefers_a_freshly_returned_x_user_id(monkeypatch):
    """If the refresh response DOES repeat x_user_id, that value wins over the
    carried-forward one — same precedence as refresh_token."""
    monkeypatch.setattr(oh, "_credentials", lambda p: ("cid", "csecret"))
    routes = {
        ("POST", "polarremote.com"): {"access_token": "AT2", "expires_in": 3600, "x_user_id": 111}
    }
    async with _client(routes) as client:
        bundle = await oh.refresh_tokens(client, "polar", "OLD_RT", x_user_id="999")
    assert bundle["x_user_id"] == 111


async def test_ensure_fresh_carries_x_user_id_into_the_refresh(monkeypatch):
    """The direct sync's ensure_fresh call forwards the old Polar account identity."""
    monkeypatch.setattr(oh, "_credentials", lambda p: ("cid", "csecret"))
    routes = {("POST", "polarremote.com"): {"access_token": "AT2", "expires_in": 3600}}
    bundle = {
        "access_token": "AT1",
        "refresh_token": "OLD_RT",
        "expires_at": "2000-01-01T00:00:00+00:00",  # already expired
        "x_user_id": "999",
    }
    async with _client(routes) as client:
        new_bundle = await oh.ensure_fresh(client, "polar", bundle)
    assert new_bundle["access_token"] == "AT2"
    assert new_bundle["x_user_id"] == "999"


async def test_fetch_oura_maps_all_streams():
    since = datetime.datetime(2024, 3, 1, tzinfo=datetime.UTC)
    routes = {
        ("GET", "/v2/usercollection/heartrate"): {
            "data": [{"bpm": 60, "timestamp": "2024-03-01T07:30:00+00:00"}]
        },
        ("GET", "/v2/usercollection/daily_activity"): {
            "data": [{"day": "2024-03-01", "steps": 8000}]
        },
        ("GET", "/v2/usercollection/daily_spo2"): {
            "data": [{"day": "2024-03-01", "spo2_percentage": {"average": 97.0}}]
        },
    }
    async with _client(routes) as client:
        result = await oh.fetch_readings(
            client, "oura", "AT", since, since + datetime.timedelta(days=1)
        )
    by = _by_metric(result.samples)
    assert by[MetricType.heart_rate] and by[MetricType.steps] and by[MetricType.oxygen_saturation]


async def test_fetch_dexcom_maps_glucose():
    since = datetime.datetime(2024, 3, 1, tzinfo=datetime.UTC)
    routes = {
        ("GET", "/v3/users/self/egvs"): {
            "records": [{"systemTime": "2024-03-01T08:00:00", "value": 110, "unit": "mg/dL"}]
        }
    }
    async with _client(routes) as client:
        result = await oh.fetch_readings(
            client, "dexcom", "AT", since, since + datetime.timedelta(days=1)
        )
    assert result.samples and result.samples[0].metric_type == MetricType.blood_glucose


async def test_fetch_401_raises_revoked():
    since = datetime.datetime(2024, 3, 1, tzinfo=datetime.UTC)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        # 401 is the typed OAuthUnauthorized (a subclass) so the sync layer can force one
        # Refresh once and retry before requiring reconnection.
        with pytest.raises(oh.OAuthUnauthorized):
            await oh.fetch_readings(client, "oura", "AT", since, since + datetime.timedelta(days=1))


async def test_oura_subendpoint_failure_is_isolated():
    """One failing Oura sub-endpoint (here daily_activity → 404) must NOT lose the other data
    types — the per-type isolation lesson. Only a 401 aborts (to trigger the refresh-retry)."""
    since = datetime.datetime(2024, 3, 1, tzinfo=datetime.UTC)
    routes = {
        ("GET", "/v2/usercollection/heartrate"): {
            "data": [{"bpm": 60, "timestamp": "2024-03-01T07:30:00+00:00"}]
        },
        # daily_activity intentionally absent → 404 → isolated, not fatal.
        ("GET", "/v2/usercollection/daily_spo2"): {
            "data": [{"day": "2024-03-01", "spo2_percentage": {"average": 97.0}}]
        },
    }
    async with _client(routes) as client:
        result = await oh.fetch_readings(
            client, "oura", "AT", since, since + datetime.timedelta(days=1)
        )
    by = _by_metric(result.samples)
    assert result.failures
    assert by.get(MetricType.heart_rate) and by.get(MetricType.oxygen_saturation)  # survived
    assert not by.get(MetricType.steps)  # the failed endpoint's data is simply absent


# --- deepened connectors: the readiness inputs ---------------------------------
# Before this, HRV reached us ONLY via on-device Android Health Connect, so web/iOS users
# had no HRV series at all and no readiness score was possible for them. These assert the
# cloud connectors actually supply it — and that we never conflate the two HRV methods.


def test_map_oura_sleep_yields_readiness_vitals():
    body = {
        "data": [
            {
                "day": "2024-03-01",
                "type": "long_sleep",
                "average_hrv": 44,
                "lowest_heart_rate": 51,
                "average_breath": 14.2,
            }
        ]
    }
    by = _by_metric(oh.map_oura_sleep(body))
    # Oura's average_hrv is RMSSD -> `hrv`, never `hrv_sdnn` (Apple's SDNN is a different stat).
    assert by[MetricType.hrv][0].value == 44 and by[MetricType.hrv][0].unit == "ms"
    assert MetricType.hrv_sdnn not in by
    assert by[MetricType.resting_heart_rate][0].value == 51
    assert by[MetricType.respiratory_rate][0].value == pytest.approx(14.2)
    assert by[MetricType.hrv][0].measured_at == day_stamp(datetime.date(2024, 3, 1))


def test_map_oura_sleep_skips_naps():
    """A nap is not a resting baseline — including it would corrupt the HRV/RHR series."""
    body = {
        "data": [
            {"day": "2024-03-01", "type": "late_nap", "average_hrv": 90, "lowest_heart_rate": 70},
            {"day": "2024-03-01", "type": "long_sleep", "average_hrv": 44},
        ]
    }
    samples = oh.map_oura_sleep(body)
    assert [s.value for s in samples if s.metric_type == MetricType.hrv] == [44]


def test_map_oura_sleep_tolerates_missing_fields():
    samples = oh.map_oura_sleep({"data": [{"day": "2024-03-01", "type": "long_sleep"}]})
    assert samples == []


def test_map_oura_readiness_keeps_temperature_deviation_custom():
    """It is a DELTA (°C from the wearer's own baseline), not an absolute body temperature —
    filing it under `temperature` would shade a -0.2 against the fever band."""
    body = {"data": [{"day": "2024-03-01", "temperature_deviation": -0.24}]}
    s = oh.map_oura_readiness(body)[0]
    assert s.metric_type == MetricType.other and s.custom_metric == "temperature_deviation"
    assert s.value == pytest.approx(-0.24)


def test_map_oura_vo2max():
    s = oh.map_oura_vo2max({"data": [{"day": "2024-03-01", "vo2_max": 47.3}]})[0]
    assert s.metric_type == MetricType.vo2max and s.value == pytest.approx(47.3)


@pytest.mark.parametrize("sleep_type", ["sleep", "late_nap", "rest", "deleted", "unknown", None])
def test_oura_only_explicit_long_sleep_enters_baseline(sleep_type):
    assert (
        oh.map_oura_sleep(
            {
                "data": [
                    {
                        "day": "2024-01-16",
                        "type": sleep_type,
                        "average_hrv": 150,
                        "lowest_heart_rate": 30,
                        "average_breath": 8,
                    }
                ]
            }
        )
        == []
    )


@pytest.mark.parametrize(
    "timestamp,day,expected",
    [
        ("2024-01-15T23:30:00-05:00", None, "2024-01-15T23:30:00-05:00"),
        ("2024-01-15T23:30:00-05:00", "2024-01-16", "2024-01-15T23:30:00-05:00"),
        (None, "2024-01-16", "2024-01-16T10:00:00+00:00"),
        ("invalid", "2024-01-16", "2024-01-16T10:00:00+00:00"),
    ],
)
def test_oura_vo2_timestamp_with_offset_and_day_fallback(timestamp, day, expected):
    samples = oh.map_oura_vo2max({"data": [{"timestamp": timestamp, "day": day, "vo2_max": 48.5}]})
    assert len(samples) == 1
    assert samples[0].measured_at.isoformat() == expected
    assert samples[0].value == 48.5


def test_oura_vo2_without_any_valid_date_is_skipped():
    assert oh.map_oura_vo2max({"data": [{"vo2_max": 48.5}]}) == []


def test_oura_vo2_malformed_rows_are_skipped_not_an_endpoint_failure():
    # Contract "Failure semantics": a single malformed item is skipped, never a failure.
    good = {"timestamp": "2024-01-16T07:00:00+00:00", "day": "2024-01-16", "vo2_max": 48}
    samples = oh.map_oura_vo2max(
        {
            "data": [
                "junk",
                {"timestamp": 5, "day": 7, "vo2_max": 48},
                {"day": "2024-01-16", "vo2_max": "48"},
                {"day": "2024-01-16", "vo2_max": True},
                good,
            ]
        }
    )
    assert [s.value for s in samples] == [48.0]


def test_oura_sleep_missing_type_does_not_invent_a_main_night(caplog):
    assert oh.map_oura_sleep({"data": [{"day": "2024-01-16", "average_hrv": 150}]}) == []
    assert [r.getMessage() for r in caplog.records] == ["skipped 1 malformed Oura sleep row(s)"]


@pytest.mark.parametrize("sleep_type", ["sleep", "late_nap", "rest", "deleted", "unknown"])
def test_oura_sleep_intentional_exclusions_are_not_malformed(sleep_type, caplog):
    assert oh.map_oura_sleep({"data": [{"type": sleep_type, "average_hrv": 150}]}) == []
    assert caplog.records == []


@pytest.mark.parametrize("field", ["average_hrv", "lowest_heart_rate", "average_breath"])
@pytest.mark.parametrize(
    "value",
    [10**400, float("nan"), float("inf"), float("-inf"), "48", True],
    ids=["overflow", "nan", "infinity", "negative-infinity", "string", "boolean"],
)
def test_oura_sleep_malformed_scalar_skips_the_whole_row(field, value, caplog):
    good = {
        "day": "2024-01-16",
        "type": "long_sleep",
        "average_hrv": 44,
        "lowest_heart_rate": 51,
        "average_breath": 14.2,
    }
    bad = {**good, field: value, "id": "private-sleep-id"}
    samples = oh.map_oura_sleep({"data": [good, bad, {**good, "day": "2024-01-17"}]})
    assert [(s.metric_type, s.value, s.unit) for s in samples] == [
        (MetricType.hrv, 44.0, "ms"),
        (MetricType.resting_heart_rate, 51.0, "bpm"),
        (MetricType.respiratory_rate, 14.2, "/min"),
    ] * 2
    assert [s.measured_at.isoformat() for s in samples] == [
        "2024-01-16T10:00:00+00:00",
    ] * 3 + ["2024-01-17T10:00:00+00:00"] * 3
    assert [r.getMessage() for r in caplog.records] == ["skipped 1 malformed Oura sleep row(s)"]


@pytest.mark.parametrize(
    "bad",
    ["junk", {"type": []}, {"type": {}}, {"type": 7}, {"day": 7}, {"day": "invalid"}],
    ids=["non-object", "list-type", "object-type", "numeric-type", "numeric-day", "invalid-day"],
)
def test_oura_sleep_malformed_shape_is_counted_between_good_rows(bad, caplog):
    good = {"day": "2024-01-16", "type": "long_sleep", "average_hrv": 44}
    bad_row = {**good, **bad} if isinstance(bad, dict) else bad
    samples = oh.map_oura_sleep({"data": [good, bad_row, {**good, "day": "2024-01-17"}]})
    assert [s.value for s in samples] == [44.0, 44.0]
    assert [r.getMessage() for r in caplog.records] == ["skipped 1 malformed Oura sleep row(s)"]


@pytest.mark.parametrize(
    "bad",
    [
        "junk",
        {"vo2_max": 10**400},
        {"vo2_max": float("nan")},
        {"vo2_max": float("inf")},
        {"vo2_max": float("-inf")},
        {"vo2_max": "48"},
        {"vo2_max": True},
        {"timestamp": None, "day": None},
        {"timestamp": "invalid", "day": "invalid"},
        {"timestamp": 5, "day": 7},
        {"timestamp": "0001-01-01T00:00:00+14:00", "day": "2024-01-16"},
        {"timestamp": "9999-12-31T23:59:59-14:00", "day": "2024-01-16"},
    ],
    ids=[
        "non-object",
        "overflow",
        "nan",
        "infinity",
        "negative-infinity",
        "string",
        "boolean",
        "no-date",
        "invalid-dates",
        "numeric-dates",
        "utc-underflow",
        "utc-overflow",
    ],
)
def test_oura_vo2_malformed_row_is_counted_between_good_rows(bad, caplog):
    good = {"timestamp": "2024-01-15T23:30:00-05:00", "vo2_max": 48}
    bad_row = {**good, **bad, "id": "private-vo2-id"} if isinstance(bad, dict) else bad
    samples = oh.map_oura_vo2max({"data": [good, bad_row, {"day": "2024-01-17", "vo2_max": 49}]})
    assert [(s.value, s.measured_at.isoformat()) for s in samples] == [
        (48.0, "2024-01-15T23:30:00-05:00"),
        (49.0, "2024-01-17T10:00:00+00:00"),
    ]
    assert [r.getMessage() for r in caplog.records] == ["skipped 1 malformed Oura VO2max row(s)"]


async def test_oura_malformed_rows_do_not_hold_the_sync_cursor(client, monkeypatch, caplog):
    import app.db as db
    from app.models.integration import Integration
    from app.security.principal import Principal
    from tests.test_oauth_sync import _auth, _make_integration, _register

    # A sync re-checks the target-family policy, which counts a connector only when the
    # server holds its credentials.
    monkeypatch.setattr(oh, "is_enabled", lambda provider: True)
    token, family, member = await _register(client, "oura-row-skip@example.com")
    integration_id = await _make_integration(
        family,
        member,
        {"access_token": "AT", "expires_at": "2999-01-01T00:00:00+00:00"},
        connected_by_user_id=await _creator_user_id(family),
    )
    good_sleep = {"day": "2024-01-16", "type": "long_sleep", "average_hrv": 44}
    good_vo2 = {"timestamp": "2024-01-15T23:30:00-05:00", "vo2_max": 48}

    def handler(request):
        if request.url.path.endswith("/sleep"):
            return httpx.Response(
                200,
                json={
                    "data": [
                        good_sleep,
                        {**good_sleep, "type": []},
                        {**good_sleep, "average_hrv": 10**400},
                        {**good_sleep, "day": "2024-01-17"},
                    ]
                },
            )
        if request.url.path.endswith("/vO2_max"):
            return httpx.Response(
                200,
                json={
                    "data": [
                        good_vo2,
                        {**good_vo2, "vo2_max": 10**400},
                        {**good_vo2, "timestamp": "0001-01-01T00:00:00+14:00"},
                        {"day": "2024-01-17", "vo2_max": 49},
                    ]
                },
            )
        return httpx.Response(204)

    async_client = httpx.AsyncClient
    monkeypatch.setattr(
        oh.httpx,
        "AsyncClient",
        lambda **kwargs: async_client(transport=httpx.MockTransport(handler), **kwargs),
    )
    until = datetime.datetime(2024, 1, 18, tzinfo=datetime.UTC)
    monkeypatch.setattr(oh, "_now", lambda: until)
    async with db.SessionLocal() as session:
        integration = await session.get(Integration, integration_id)
        changed = await oh.sync_oauth_integration(session, integration, Principal.worker("test"))
        await session.commit()
        assert changed == 4
        assert integration.status == "active"
        assert integration.last_synced_at == until
        assert integration.last_error is None
        assert integration.reading_count == 4
    response = await client.get(
        f"/families/{family}/measurements",
        params={"member_id": member, "start": "2024-01-15", "end": "2024-01-18"},
        headers=_auth(token),
    )
    assert response.status_code == 200, response.text
    rows = response.json()
    assert sorted((r["metric_type"], r["value"]) for r in rows) == [
        ("hrv", 44.0),
        ("hrv", 44.0),
        ("vo2max", 48.0),
        ("vo2max", 49.0),
    ]
    assert [r.getMessage() for r in caplog.records if r.name == "dossiermd.oauth_health"] == [
        "skipped 2 malformed Oura VO2max row(s)",
        # Night mapping also rejects the two older scalar-only rows; vitals keep them.
        "skipped 4 malformed Oura sleep row(s)",
        "skipped 2 malformed Oura sleep row(s)",
    ]


def test_map_fitbit_hrv_is_rmssd():
    body = {"hrv": [{"dateTime": "2024-03-01", "value": {"dailyRmssd": 38.2, "deepRmssd": 41.0}}]}
    s = oh.map_fitbit_hrv(body)[0]
    assert s.metric_type == MetricType.hrv and s.value == pytest.approx(38.2)


def test_map_fitbit_spo2_accepts_bare_list_shape():
    """This Fitbit endpoint answers a LIST for a date range, unlike its siblings."""
    rows = [{"dateTime": "2024-03-01", "value": {"avg": 96.4, "min": 91.0}}]
    assert oh.map_fitbit_spo2(rows)[0].value == pytest.approx(96.4)
    assert oh.map_fitbit_spo2({"spo2": rows})[0].value == pytest.approx(96.4)


def test_map_fitbit_breathing_and_calories():
    br = oh.map_fitbit_breathing(
        {"br": [{"dateTime": "2024-03-01", "value": {"breathingRate": 15.5}}]}
    )
    assert br[0].metric_type == MetricType.respiratory_rate and br[0].value == pytest.approx(15.5)
    cal = oh.map_fitbit_calories(
        {"activities-calories": [{"dateTime": "2024-03-01", "value": "2410"}]}
    )
    assert cal[0].metric_type == MetricType.calories_burned and cal[0].value == 2410


def test_map_fitbit_vo2max_handles_banded_value():
    """Fitbit reports either a number or a band like "40-44"; a band takes its midpoint."""
    exact = oh.map_fitbit_vo2max(
        {"cardioScore": [{"dateTime": "2024-03-01", "value": {"vo2Max": "42.5"}}]}
    )
    assert exact[0].value == pytest.approx(42.5)
    banded = oh.map_fitbit_vo2max(
        {"cardioScore": [{"dateTime": "2024-03-01", "value": {"vo2Max": "40-44"}}]}
    )
    assert banded[0].value == pytest.approx(42.0)
    junk = oh.map_fitbit_vo2max(
        {"cardioScore": [{"dateTime": "2024-03-01", "value": {"vo2Max": "n/a"}}]}
    )
    assert junk == []


def test_map_withings_body_composition_and_vo2max():
    body = {
        "body": {
            "measuregrps": [
                {
                    "date": 1709280000,
                    "measures": [
                        {"type": 76, "value": 3421, "unit": -2},  # muscle mass kg
                        {"type": 88, "value": 310, "unit": -1},  # bone mass kg
                        {"type": 123, "value": 471, "unit": -1},  # VO2 max
                    ],
                }
            ]
        }
    }
    samples = oh.map_withings(body)
    by_custom = {s.custom_metric: s for s in samples if s.custom_metric}
    assert by_custom["muscle_mass"].value == pytest.approx(34.21)
    assert by_custom["muscle_mass"].unit == "kg"
    assert by_custom["bone_mass"].unit == "kg"
    vo2 = next(s for s in samples if s.metric_type == MetricType.vo2max)
    assert vo2.value == pytest.approx(47.1) and vo2.unit == "mL/kg/min"


async def test_fetch_oura_pulls_hrv_resting_hr_and_breathing():
    since = datetime.datetime(2024, 3, 1, tzinfo=datetime.UTC)
    routes = {
        ("GET", "/v2/usercollection/heartrate"): {"data": []},
        ("GET", "/v2/usercollection/daily_activity"): {"data": []},
        ("GET", "/v2/usercollection/daily_spo2"): {"data": []},
        ("GET", "/v2/usercollection/sleep"): {
            "data": [
                {
                    "day": "2024-03-01",
                    "type": "long_sleep",
                    "average_hrv": 44,
                    "lowest_heart_rate": 51,
                    "average_breath": 14.2,
                }
            ]
        },
        ("GET", "/v2/usercollection/daily_readiness"): {
            "data": [{"day": "2024-03-01", "temperature_deviation": 0.3}]
        },
        ("GET", "/v2/usercollection/vO2_max"): {"data": [{"day": "2024-03-01", "vo2_max": 47.3}]},
    }
    async with _client(routes) as client:
        result = await oh.fetch_readings(
            client, "oura", "AT", since, since + datetime.timedelta(days=1)
        )
    by = _by_metric(result.samples)
    assert by[MetricType.hrv] and by[MetricType.resting_heart_rate]
    assert by[MetricType.respiratory_rate] and by[MetricType.vo2max]


async def test_legacy_grant_missing_new_scope_does_not_look_revoked():
    """A grant issued before the scope list grew answers 403 for the NEW endpoints forever.
    Those scope-optional endpoints are reported unavailable — never a failure, never a
    reconnect — while the pre-existing ones keep syncing. A 401 is different: it always
    propagates so the sync refreshes and retries."""
    since = datetime.datetime(2024, 3, 1, tzinfo=datetime.UTC)

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        # Everything added after launch 403s, as an old Fitbit grant does.
        if any(p in url for p in ("/hrv/", "/spo2/", "/br/", "/cardioscore/")):
            return httpx.Response(403, json={})
        if "weight" in url:
            return httpx.Response(
                200,
                json={"weight": [{"date": "2024-03-01", "time": "08:00:00", "weight": 80.0}]},
            )
        return httpx.Response(204)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="https://api.fitbit.com"
    ) as client:
        result = await oh.fetch_readings(
            client, "fitbit", "AT", since, since + datetime.timedelta(days=1)
        )
    # The sync survives and still returns what the old scope DOES cover.
    assert result.failures == []  # a narrower grant never holds the cursor
    assert result.unavailable == ["hrv", "spo2", "br", "cardioscore"]
    assert any(s.metric_type == MetricType.weight for s in result.samples)


async def test_fitbit_401_on_a_pre_existing_endpoint_still_aborts():
    """The safety net for the test above: a genuinely revoked token 401s on the endpoints that
    predate the scope change, and those are NOT optional — so reauth is still triggered."""
    since = datetime.datetime(2024, 3, 1, tzinfo=datetime.UTC)

    def handler(request: httpx.Request) -> httpx.Response:
        if "body/log/weight" in str(request.url):
            return httpx.Response(401, json={})
        return httpx.Response(204)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="https://api.fitbit.com"
    ) as client:
        with pytest.raises(oh.OAuthUnauthorized):
            await oh.fetch_readings(
                client, "fitbit", "AT", since, since + datetime.timedelta(days=1)
            )


# The OAuth2 scopes of Oura's official v2 OpenAPI document,
# https://cloud.ouraring.com/v2/static/json/openapi-1.41.json (retrieved 2026-10-06).
OURA_V2_SCOPES = {
    "email",
    "personal",
    "daily",
    "heartrate",
    "workout",
    "tag",
    "session",
    "spo2",
    "heart_health",
}


def test_oura_scope_requests_only_documented_v2_scopes():
    requested = oh._SCOPE["oura"].split()
    assert requested == ["personal", "daily", "heartrate", "spo2", "workout", "heart_health"]
    assert set(requested) <= OURA_V2_SCOPES
    assert "spo2Daily" not in requested


async def test_oura_subendpoint_401_still_aborts():
    """A 401 on any sub-endpoint aborts the fetch (raises OAuthUnauthorized) so the sync layer's
    refresh+retry runs — it is NOT swallowed like a 404."""
    since = datetime.datetime(2024, 3, 1, tzinfo=datetime.UTC)

    def handler(request: httpx.Request) -> httpx.Response:
        if "daily_activity" in str(request.url):
            return httpx.Response(401, json={})
        return httpx.Response(200, json={"data": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(oh.OAuthUnauthorized):
            await oh.fetch_readings(client, "oura", "AT", since, since + datetime.timedelta(days=1))


@pytest.mark.parametrize(
    "retry_after,expected_calls,expected_sleeps",
    [
        ("0", 3, [0, 0]),
        ("60", 3, [60, 60]),
        ("61", 1, []),
        (None, 1, []),
        ("bad", 1, []),
        ("-1", 1, []),
        ("Mon, 05 Oct 2026 12:00:02 GMT", 3, [2, 2]),
        ("Mon, 05 Oct 2026 11:59:59 GMT", 3, [0, 0]),
    ],
)
async def test_rate_limit_retry_is_bounded(
    monkeypatch, retry_after, expected_calls, expected_sleeps
):
    monkeypatch.setattr(oh, "_now", lambda: datetime.datetime(2026, 10, 5, 12, tzinfo=datetime.UTC))
    calls, sleeps = [], []

    async def sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(oh.asyncio, "sleep", sleep)

    def handler(request):
        calls.append(request)
        headers = {} if retry_after is None else {"Retry-After": retry_after}
        return httpx.Response(429, headers=headers)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(oh.OAuthError, match="^rate_limited$"):
            await oh._get_json(client, "https://api.ouraring.com/test", "AT")
    assert len(calls) == expected_calls
    assert sleeps == expected_sleeps


async def test_retry_can_succeed_and_401_still_raises(monkeypatch):
    responses = iter(
        [
            httpx.Response(429, headers={"Retry-After": "0"}),
            httpx.Response(200, json={"data": []}),
            httpx.Response(401),
        ]
    )

    async def sleep(seconds):
        assert seconds == 0

    monkeypatch.setattr(oh.asyncio, "sleep", sleep)
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: next(responses))
    ) as client:
        assert await oh._get_json(client, "https://api.ouraring.com/test", "AT") == {"data": []}
        with pytest.raises(oh.OAuthUnauthorized):
            await oh._get_json(client, "https://api.ouraring.com/test", "AT")


@pytest.mark.parametrize(
    "body,mapper,recursive",
    [
        (b"not-json", lambda body: [], False),
        (b"[]", lambda body: [], True),
        (b"[]", lambda body: body.get("data"), False),
        (b"{}", lambda body: float("bad"), False),
        (b"{}", lambda body: float(None), False),
        (b"{}", lambda body: body["data"], False),
    ],
)
async def test_mapper_and_json_failures_are_isolated(body, mapper, recursive, monkeypatch):
    # JSONDecodeError, RecursionError, AttributeError, ValueError, TypeError and KeyError:
    # one uniform tuple, never an escaped crash.
    if recursive:
        # CPython's JSON depth limit varies by version; exercise the parser failure directly.
        def too_deep(raw):
            raise RecursionError("JSON nesting limit")

        monkeypatch.setattr(oh.json, "loads", too_deep)
    result = oh.FetchResult([], [])
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, content=body))
    ) as client:
        await oh._isolate_subfetch(
            result.samples,
            client,
            "https://api.ouraring.com/test",
            "AT",
            None,
            mapper,
            failures=result.failures,
            name="daily_activity",
        )
    assert result.samples == []
    assert result.failures == ["daily_activity"]
    assert result.unavailable == []


@pytest.mark.parametrize(
    "status,optional,not_found_empty,failures,unavailable",
    [
        (403, True, False, [], ["vO2_max"]),  # the grant lacks the scope: unavailable, cursor moves
        (403, False, False, ["vO2_max"], []),  # a required endpoint refused: holds the cursor
        (404, False, False, ["vO2_max"], []),  # undocumented 404: a failure
        (404, False, True, [], []),  # documented "no data" 404: empty
        (204, False, False, [], []),  # no content: empty
        (500, True, False, ["vO2_max"], []),  # optional, but a server error: a failure
    ],
)
async def test_subfetch_status_follows_the_contract_failure_semantics(
    status, optional, not_found_empty, failures, unavailable
):
    result = oh.FetchResult([], [])
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(status))
    ) as client:
        await oh._isolate_subfetch(
            result.samples,
            client,
            "https://api.ouraring.com/v2/usercollection/vO2_max",
            "AT",
            None,
            oh.map_oura_vo2max,
            scope_optional=optional,
            failures=result.failures,
            unavailable=result.unavailable,
            name="vO2_max",
            not_found_empty=not_found_empty,
        )
    assert (result.failures, result.unavailable) == (failures, unavailable)


async def test_scope_optional_401_still_propagates_for_the_sync_refresh():
    result = oh.FetchResult([], [])
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(401))
    ) as client:
        with pytest.raises(oh.OAuthUnauthorized):
            await oh._isolate_subfetch(
                result.samples,
                client,
                "https://api.ouraring.com/v2/usercollection/vO2_max",
                "AT",
                None,
                oh.map_oura_vo2max,
                scope_optional=True,
                failures=result.failures,
                unavailable=result.unavailable,
                name="vO2_max",
            )
    assert (result.failures, result.unavailable) == ([], [])


def test_classifier_reraises_401_and_sorts_the_rest():
    failures, unavailable = [], []
    with pytest.raises(oh.OAuthUnauthorized):
        oh._classify_subfetch_error(
            oh.OAuthUnauthorized("401"),
            name="x",
            failures=failures,
            unavailable=unavailable,
            scope_optional=True,
        )
    oh._classify_subfetch_error(
        oh.OAuthForbidden("403"),
        name="x",
        failures=failures,
        unavailable=unavailable,
        scope_optional=True,
    )
    oh._classify_subfetch_error(KeyError("k"), name="y", failures=failures, unavailable=unavailable)
    oh._classify_subfetch_error(KeyError("k"), name="y", failures=failures, unavailable=unavailable)
    assert (failures, unavailable) == (["y"], ["x"])


async def test_one_sync_sleeps_at_most_the_rate_limit_budget(monkeypatch):
    sleeps = []

    async def sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(oh.asyncio, "sleep", sleep)
    # sync_oauth_integration sets this per sync; 40 s fits once, never twice.
    budget = oh._retry_sleep_left.set([float(oh.RATE_LIMIT_MAX_WAIT_S)])
    try:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda r: httpx.Response(429, headers={"Retry-After": "40"})
            )
        ) as client:
            for _ in range(2):
                with pytest.raises(oh.OAuthError, match="^rate_limited$"):
                    await oh._get_json(client, "https://api.ouraring.com/test", "AT")
    finally:
        oh._retry_sleep_left.reset(budget)
    assert sleeps == [40]


@pytest.mark.parametrize("bounded", [False, True])
async def test_request_json_rejects_null_body(bounded):
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, content=b"null"))
    ) as client:
        with pytest.raises(ValueError):
            await oh._request_json(client, "https://api.ouraring.com/test", "AT", bounded=bounded)


@pytest.mark.parametrize("bounded", [False, True])
@pytest.mark.parametrize(
    "status,body,not_found_empty",
    [(200, b"", False), (204, b"null", False), (404, b"null", True)],
)
async def test_request_json_returns_none_for_no_content(bounded, status, body, not_found_empty):
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(status, content=body))
    ) as client:
        assert (
            await oh._request_json(
                client,
                "https://api.ouraring.com/test",
                "AT",
                bounded=bounded,
                not_found_empty=not_found_empty,
            )
            is None
        )


@pytest.mark.parametrize("bounded", [False, True])
async def test_subfetch_null_body_keeps_earlier_pages(bounded):
    responses = iter(
        [
            httpx.Response(
                200,
                json={
                    "data": [{"day": "2024-03-01", "steps": 9034}],
                    "next_token": "more",
                },
            ),
            httpx.Response(200, content=b"null"),
        ]
    )
    result = oh.FetchResult([], [])
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: next(responses))
    ) as client:
        await oh._isolate_subfetch(
            result.samples,
            client,
            "https://api.ouraring.com/test",
            "AT",
            None,
            oh.map_oura_activity,
            failures=result.failures,
            unavailable=result.unavailable,
            name="daily_activity",
            cursor_key="next_token",
            bounded=bounded,
        )
    assert [(s.metric_type, s.value) for s in result.samples] == [(MetricType.steps, 9034)]
    assert result.failures == ["daily_activity"]
    assert result.unavailable == []


@pytest.mark.parametrize("bounded", [False, True])
@pytest.mark.parametrize("cursor", [0, False, [], {}], ids=["zero", "false", "list", "object"])
async def test_subfetch_malformed_cursor_keeps_first_page(bounded, cursor):
    result = oh.FetchResult([], [])
    body = {"data": [{"day": "2024-03-01", "steps": 9034}], "next_token": cursor}
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json=body))
    ) as client:
        await oh._isolate_subfetch(
            result.samples,
            client,
            "https://api.ouraring.com/test",
            "AT",
            None,
            oh.map_oura_activity,
            failures=result.failures,
            unavailable=result.unavailable,
            name="daily_activity",
            cursor_key="next_token",
            bounded=bounded,
        )
    assert [(s.metric_type, s.value) for s in result.samples] == [(MetricType.steps, 9034)]
    assert result.failures == ["daily_activity"]
    assert result.unavailable == []


@pytest.mark.parametrize("bounded", [False, True])
@pytest.mark.parametrize(
    "cursor_fields",
    [{}, {"next_token": None}, {"next_token": ""}],
    ids=["missing", "null", "empty_string"],
)
async def test_subfetch_end_cursors_keep_first_page(bounded, cursor_fields):
    result = oh.FetchResult([], [])
    body = {"data": [{"day": "2024-03-01", "steps": 9034}], **cursor_fields}
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json=body))
    ) as client:
        await oh._isolate_subfetch(
            result.samples,
            client,
            "https://api.ouraring.com/test",
            "AT",
            None,
            oh.map_oura_activity,
            failures=result.failures,
            unavailable=result.unavailable,
            name="daily_activity",
            cursor_key="next_token",
            bounded=bounded,
        )
    assert [(s.metric_type, s.value) for s in result.samples] == [(MetricType.steps, 9034)]
    assert (result.failures, result.unavailable) == ([], [])


@pytest.mark.parametrize("bounded", [False, True])
async def test_subfetch_repeated_cursor_keeps_mapped_pages(bounded):
    responses = iter(
        [
            httpx.Response(
                200,
                json={
                    "data": [{"day": "2024-03-01", "steps": 9034}],
                    "next_token": "more",
                },
            ),
            httpx.Response(
                200,
                json={
                    "data": [{"day": "2024-03-02", "steps": 5000}],
                    "next_token": "more",
                },
            ),
        ]
    )
    result = oh.FetchResult([], [])
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: next(responses))
    ) as client:
        await oh._isolate_subfetch(
            result.samples,
            client,
            "https://api.ouraring.com/test",
            "AT",
            None,
            oh.map_oura_activity,
            failures=result.failures,
            unavailable=result.unavailable,
            name="daily_activity",
            cursor_key="next_token",
            bounded=bounded,
        )
    assert [(s.metric_type, s.value) for s in result.samples] == [
        (MetricType.steps, 9034),
        (MetricType.steps, 5000),
    ]
    assert result.failures == ["daily_activity"]
    assert result.unavailable == []


async def test_oura_all_collections_page_and_hr_chunks_have_utc_bounds():
    since = datetime.datetime(2026, 8, 1, tzinfo=datetime.UTC)
    until = since + datetime.timedelta(days=61)
    requests = []

    def handler(request):
        requests.append(request)
        page2 = request.url.params.get("next_token") == "next"
        return httpx.Response(200, json={"data": [], "next_token": None if page2 else "next"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await oh.fetch_readings(client, "oura", "AT", since, until)
    assert result.failures == [] and result.unavailable == []
    for collection in ["daily_activity", "daily_spo2", "sleep", "daily_readiness", "vO2_max"]:
        pages = [r for r in requests if r.url.path.endswith("/" + collection)]
        assert len(pages) == 2
        assert all(r.url.params["end_date"] == "2026-10-02" for r in pages)
    hr = [r for r in requests if r.url.path.endswith("/heartrate")]
    assert len(hr) == 6
    windows = [(r.url.params["start_datetime"], r.url.params["end_datetime"]) for r in hr[::2]]
    assert windows == [
        ("2026-08-01T00:00:00Z", "2026-08-31T00:00:00Z"),
        ("2026-08-31T00:00:00Z", "2026-09-30T00:00:00Z"),
        ("2026-09-30T00:00:00Z", "2026-10-01T00:00:00Z"),
    ]


@pytest.mark.parametrize("last_page", ["error", "cycle"])
async def test_oura_later_page_failure_keeps_first_page(last_page):
    def handler(request):
        if not request.url.path.endswith("/daily_activity"):
            return httpx.Response(200, json={"data": []})
        if "next_token" not in request.url.params:
            return httpx.Response(
                200, json={"data": [{"day": "2026-10-01", "steps": 123}], "next_token": "next"}
            )
        if last_page == "error":
            return httpx.Response(500)
        return httpx.Response(200, json={"data": [], "next_token": "next"})

    start = datetime.datetime(2026, 10, 1, tzinfo=datetime.UTC)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await oh._fetch_oura(client, "AT", start, start + datetime.timedelta(days=1))
    assert [s.value for s in result.samples] == [123]
    assert result.failures == ["daily_activity"]


async def test_oura_grant_without_heart_health_reports_vo2_unavailable():
    def handler(request):
        if request.url.path.endswith("/vO2_max"):
            return httpx.Response(403, json={})
        return httpx.Response(200, json={"data": []})

    start = datetime.datetime(2026, 10, 1, tzinfo=datetime.UTC)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await oh._fetch_oura(client, "AT", start, start + datetime.timedelta(days=1))
    assert (result.failures, result.unavailable) == ([], ["vO2_max"])


async def test_withings_offset_and_dexcom_end_are_fixed():
    start = datetime.datetime(2026, 8, 1, tzinfo=datetime.UTC)
    end = start + datetime.timedelta(days=61)
    calls = []

    def handler(request):
        calls.append(request)
        if request.method == "POST":
            from urllib.parse import parse_qs

            form = parse_qs(request.content.decode())
            assert form["enddate"] == [str(int(end.timestamp()))]
            offset = int(form["offset"][0])
            return httpx.Response(
                200,
                json={
                    "status": 0,
                    "body": {"measuregrps": [], "more": int(offset == 0), "offset": 5},
                },
            )
        return httpx.Response(200, json={"records": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        assert (await oh._fetch_withings(client, "AT", start, end)).failures == []
        assert (await oh._fetch_dexcom(client, "AT", start, end)).failures == []
    assert len([r for r in calls if r.method == "POST"]) == 2
    dexcom = [r for r in calls if r.method == "GET"]
    assert len(dexcom) == 3
    assert dexcom[-1].url.params["endDate"] == end.strftime("%Y-%m-%dT%H:%M:%S")


_LEGACY_COLLECTION_ENDPOINTS = [
    ("withings", "/measure", "measure", "measuregrps"),
    ("fitbit", "/1/user/-/body/log/weight/date/", "body/log/weight", "weight"),
    ("fitbit", "/1/user/-/activities/steps/date/", "activities/steps", "activities-steps"),
    ("fitbit", "/1/user/-/activities/heart/date/", "activities/heart", "activities-heart"),
    ("fitbit", "/1/user/-/hrv/date/", "hrv", "hrv"),
    ("fitbit", "/1/user/-/spo2/date/", "spo2", "spo2"),
    ("fitbit", "/1/user/-/br/date/", "br", "br"),
    ("fitbit", "/1/user/-/activities/calories/date/", "activities/calories", "activities-calories"),
    ("fitbit", "/1/user/-/cardioscore/date/", "cardioscore", "cardioScore"),
    ("dexcom", "/v3/users/self/egvs", "egvs", "records"),
    ("dexcom", "/v3/users/self/egvs", "egvs", "egvs"),
]


@pytest.mark.parametrize("provider,path,name,key", _LEGACY_COLLECTION_ENDPOINTS)
@pytest.mark.parametrize("body", [{"unexpected": "shape"}, {}], ids=["unexpected", "empty-object"])
async def test_legacy_malformed_envelope_records_failure(provider, path, name, key, body):
    def handler(request):
        if request.url.path.startswith(path):
            return httpx.Response(200, json=body)
        return httpx.Response(204)

    start = datetime.datetime(2026, 10, 1, tzinfo=datetime.UTC)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await oh.fetch_readings(
            client, provider, "AT", start, start + datetime.timedelta(days=1)
        )
    assert result == oh.FetchResult([], [name])


@pytest.mark.parametrize("provider,path,name,key", _LEGACY_COLLECTION_ENDPOINTS)
@pytest.mark.parametrize(
    "collection", [None, {}, False, ""], ids=["null", "object", "false", "string"]
)
async def test_legacy_wrong_collection_type_records_failure(provider, path, name, key, collection):
    body = {key: collection}
    if provider == "withings":
        body = {"status": 0, "body": body}

    def handler(request):
        if request.url.path.startswith(path):
            return httpx.Response(200, json=body)
        return httpx.Response(204)

    start = datetime.datetime(2026, 10, 1, tzinfo=datetime.UTC)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await oh.fetch_readings(
            client, provider, "AT", start, start + datetime.timedelta(days=1)
        )
    assert result == oh.FetchResult([], [name])


@pytest.mark.parametrize("provider,path,name,key", _LEGACY_COLLECTION_ENDPOINTS)
@pytest.mark.parametrize("response_kind", ["collection", "204", "empty-body"])
async def test_legacy_recognised_empty_collection_is_successful(
    provider, path, name, key, response_kind
):
    body = {key: []}
    if provider == "withings":
        body = {"status": 0, "body": body}

    def handler(request):
        if request.url.path.startswith(path):
            if response_kind == "204":
                return httpx.Response(204)
            if response_kind == "empty-body":
                return httpx.Response(200, content=b"")
            return httpx.Response(200, json=body)
        return httpx.Response(204)

    start = datetime.datetime(2026, 10, 1, tzinfo=datetime.UTC)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await oh.fetch_readings(
            client, provider, "AT", start, start + datetime.timedelta(days=1)
        )
    assert result == oh.FetchResult([], [])


@pytest.mark.parametrize(
    "body",
    [
        {"body": {"measuregrps": []}},
        {"status": None, "body": {"measuregrps": []}},
        {"status": False, "body": {"measuregrps": []}},
        {"status": 0},
        {"status": 0, "body": None},
        {"status": 0, "body": []},
        {"status": 0, "body": {}},
        {"status": 0, "measuregrps": []},
    ],
    ids=[
        "no-status",
        "null-status",
        "false-status",
        "no-body",
        "null-body",
        "list-body",
        "no-groups",
        "bare-groups",
    ],
)
async def test_withings_unrecognised_envelope_records_failure(body):
    start = datetime.datetime(2026, 10, 1, tzinfo=datetime.UTC)
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json=body))
    ) as client:
        result = await oh._fetch_withings(client, "AT", start, start + datetime.timedelta(days=1))
    assert result == oh.FetchResult([], ["measure"])


@pytest.mark.parametrize(
    "rows,values",
    [([], []), ([{"dateTime": "2026-10-01", "value": {"avg": 97}}], [97])],
    ids=["empty", "populated"],
)
async def test_fitbit_spo2_fetch_accepts_bare_list(rows, values):
    def handler(request):
        if "/spo2/" in request.url.path:
            return httpx.Response(200, json=rows)
        return httpx.Response(204)

    start = datetime.datetime(2026, 10, 1, tzinfo=datetime.UTC)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await oh._fetch_fitbit(client, "AT", start, start + datetime.timedelta(days=1))
    assert [sample.value for sample in result.samples] == values
    assert result.failures == result.unavailable == []


@pytest.mark.parametrize(
    "status,content,failures",
    [
        (500, b"", ["measure"]),
        (200, b'{"status":0,"body":{"measuregrps":[],"more":1,"offset":5}}', ["measure"]),
        (204, b"", []),
        (200, b"", []),
        (200, b'{"unexpected":"shape"}', ["measure"]),
        (200, b"{}", ["measure"]),
    ],
    ids=["server-error", "repeated-offset", "204", "empty-body", "unexpected", "empty-object"],
)
async def test_withings_populated_page_survives_later_response(status, content, failures):
    from urllib.parse import parse_qs

    start = datetime.datetime(2026, 10, 1, tzinfo=datetime.UTC)
    end = start + datetime.timedelta(days=1)
    offsets = []

    def handler(request):
        form = parse_qs(request.content.decode())
        offsets.append(int(form["offset"][0]))
        assert form["enddate"] == [str(int(end.timestamp()))]
        if len(offsets) > 1:
            return httpx.Response(status, content=content)
        return httpx.Response(
            200,
            json={
                "status": 0,
                "body": {
                    "measuregrps": [
                        {
                            "date": int(start.timestamp()),
                            "measures": [{"type": 1, "value": 72000, "unit": -3}],
                        }
                    ],
                    "more": 1,
                    "offset": 5,
                },
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await oh._fetch_withings(client, "AT", start, end)
    assert offsets == [0, 5]
    assert [(s.metric_type, s.value, s.measured_at) for s in result.samples] == [
        (MetricType.weight, 72, start)
    ]
    assert result.failures == failures
    assert result.unavailable == []


@pytest.mark.parametrize("status", [204, 200], ids=["204", "200-empty-body"])
async def test_withings_empty_body_is_successful(status):
    start = datetime.datetime(2026, 10, 1, tzinfo=datetime.UTC)
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(status, content=b""))
    ) as client:
        result = await oh._fetch_withings(client, "AT", start, start + datetime.timedelta(days=1))
    assert result.samples == []
    assert result.failures == []
    assert result.unavailable == []


async def test_withings_mapper_error_uses_the_uniform_classifier(monkeypatch):
    def broken(body):
        raise KeyError("measures")

    monkeypatch.setattr(oh, "map_withings", broken)
    start = datetime.datetime(2026, 8, 1, tzinfo=datetime.UTC)
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda r: httpx.Response(200, json={"status": 0, "body": {"measuregrps": []}})
        )
    ) as client:
        result = await oh._fetch_withings(client, "AT", start, start + datetime.timedelta(days=1))
    assert result.failures == ["measure"]


@pytest.mark.parametrize(
    "days,span,lengths",
    [
        (28, 0, [1]),
        (28, 27, [28]),
        (28, 28, [28, 1]),
        (28, 55, [28, 28]),
        (28, 56, [28, 28, 1]),
        (30, 29, [30]),
        (30, 90, [30, 30, 30, 1]),
    ],
)
def test_date_chunks_are_inclusive(days, span, lengths):
    since = datetime.datetime(2026, 1, 1, 23, tzinfo=datetime.UTC)
    until = since + datetime.timedelta(days=span)
    chunks = oh._date_chunks(since, until, days)
    assert [(end - start).days + 1 for start, end in chunks] == lengths
    assert chunks[0][0] == since.date() and chunks[-1][1] == until.date()
    for left, right in zip(chunks, chunks[1:], strict=False):
        assert right[0] == left[1] + datetime.timedelta(days=1)


async def test_fitbit_first_pull_requests_at_most_30_day_ranges():
    until = datetime.datetime(2026, 10, 5, 12, tzinfo=datetime.UTC)
    since = until - datetime.timedelta(days=90)
    ranges: dict[str, list[tuple[datetime.date, datetime.date]]] = {}

    def handler(request):
        prefix, dates = request.url.path.split("/date/")
        first, last = dates.removesuffix(".json").split("/")
        ranges.setdefault(prefix, []).append(
            (datetime.date.fromisoformat(first), datetime.date.fromisoformat(last))
        )
        return httpx.Response(204)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await oh.fetch_readings(client, "fitbit", "AT", since, until)
    assert (result.failures, result.unavailable) == ([], [])
    assert len(ranges) == 8
    for spans in ranges.values():
        assert all((last - first).days + 1 <= 30 for first, last in spans)
        assert spans[0][0] == since.date() and spans[-1][1] == until.date()
        for left, right in zip(spans, spans[1:], strict=False):
            assert right[0] == left[1] + datetime.timedelta(days=1)


async def test_fitbit_old_scope_403_is_unavailable_and_stops_that_endpoint():
    until = datetime.datetime(2026, 10, 5, 12, tzinfo=datetime.UTC)
    since = until - datetime.timedelta(days=90)
    denied = []

    def handler(request):
        if "/hrv/" in request.url.path:
            denied.append(request)
            return httpx.Response(403, json={})
        return httpx.Response(204)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await oh.fetch_readings(client, "fitbit", "AT", since, until)
    assert (result.failures, result.unavailable) == ([], ["hrv"])
    assert len(denied) == 1  # later chunks of a refused endpoint are not requested


@pytest.mark.parametrize("provider", ["withings", "oura", "fitbit", "dexcom"])
async def test_existing_fetchers_read_bounded_identity_bodies(provider):
    encodings = []

    def handler(request):
        encodings.append(request.headers.get("Accept-Encoding"))
        # A declared length over DATA_MAX_BYTES is refused before the body is read.
        return httpx.Response(
            200, headers={"Content-Length": str(oh.DATA_MAX_BYTES + 1)}, content=b"{}"
        )

    start = datetime.datetime(2026, 10, 1, tzinfo=datetime.UTC)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await oh.fetch_readings(
            client, provider, "AT", start, start + datetime.timedelta(days=1)
        )
    assert encodings and set(encodings) == {"identity"}
    assert result.samples == [] and result.failures


async def test_withings_status_401_body_is_unauthorized():
    """Withings answers a revoked token with HTTP 200 and body status 401; the sync-level
    refresh-and-retry must run, so it is never recorded as an ordinary failure."""
    start = datetime.datetime(2026, 10, 1, tzinfo=datetime.UTC)
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"status": 401}))
    ) as client:
        with pytest.raises(oh.OAuthUnauthorized):
            await oh._fetch_withings(client, "AT", start, start + datetime.timedelta(days=1))


def test_granted_scopes_come_from_the_recorded_token_response():
    assert oh._granted_scopes({"scope": "personal daily heartrate"}) == {
        "personal",
        "daily",
        "heartrate",
    }
    assert oh._granted_scopes({"scope": "user.info,user.metrics"}) == {
        "user.info",
        "user.metrics",
    }
    assert oh._granted_scopes({"scope": None}) is None
    assert oh._granted_scopes({}) is None


async def test_recorded_grant_without_heart_health_never_requests_vo2_max():
    """A vendor may answer a missing scope with 401, which would abort the sync. When the
    grant's scopes are recorded, an endpoint they don't cover is never requested."""
    paths = []

    def handler(request):
        paths.append(request.url.path)
        return httpx.Response(200, json={"data": []})

    start = datetime.datetime(2026, 10, 1, tzinfo=datetime.UTC)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await oh.fetch_readings(
            client,
            "oura",
            "AT",
            start,
            start + datetime.timedelta(days=1),
            scopes=frozenset({"personal", "daily", "heartrate", "spo2Daily"}),
        )
    assert (result.failures, result.unavailable) == ([], ["vO2_max", "workout"])
    assert not any(p.endswith("/vO2_max") for p in paths)
    assert any(p.endswith("/daily_activity") for p in paths)


@pytest.mark.parametrize(
    "scopes,status,requested,unavailable",
    [
        (frozenset({"heart_health", "spo2", "workout"}), 200, True, []),
        (frozenset({"heart_health", "spo2Daily", "workout"}), 200, True, []),
        (frozenset({"heart_health", "daily", "workout"}), 401, False, ["daily_spo2"]),
        (None, 403, True, ["daily_spo2"]),
    ],
    ids=["spo2", "spo2Daily", "neither", "unknown_grant_403"],
)
async def test_oura_daily_spo2_scope_aliases(scopes, status, requested, unavailable):
    paths = []

    def handler(request):
        paths.append(request.url.path)
        if request.url.path.endswith("/daily_spo2"):
            return httpx.Response(
                status,
                json={"data": [{"day": "2026-10-01", "spo2_percentage": {"average": 98}}]},
            )
        return httpx.Response(200, json={"data": []})

    start = datetime.datetime(2026, 10, 1, tzinfo=datetime.UTC)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await oh.fetch_readings(
            client, "oura", "AT", start, start + datetime.timedelta(days=1), scopes=scopes
        )
    assert (result.failures, result.unavailable) == ([], unavailable)
    assert sum(p.endswith("/daily_spo2") for p in paths) == int(requested)
    assert [(s.metric_type, s.value) for s in result.samples] == (
        [(MetricType.oxygen_saturation, 98)] if status == 200 else []
    )


@pytest.mark.parametrize("scopes", [None, frozenset({"spo2"}), frozenset({"spo2Daily"})])
async def test_oura_daily_spo2_401_propagates(scopes):
    paths = []

    def handler(request):
        paths.append(request.url.path)
        if request.url.path.endswith("/daily_spo2"):
            return httpx.Response(401, json={})
        return httpx.Response(200, json={"data": []})

    start = datetime.datetime(2026, 10, 1, tzinfo=datetime.UTC)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(oh.OAuthUnauthorized):
            await oh.fetch_readings(
                client, "oura", "AT", start, start + datetime.timedelta(days=1), scopes=scopes
            )
    assert sum(p.endswith("/daily_spo2") for p in paths) == 1


def test_polar_six_series_preserve_identity_time_and_units():
    hr_day = {
        "polar_user": "https://polaraccesslink.com/v3/users/627139",
        "date": "2026-10-01",
        "heart_rate_samples": [
            {"sample_time": "23:59:59", "heart_rate": 61},
            {"sample_time": "00:00:01", "heart_rate": 62},
        ],
    }
    hr = oh.map_polar_continuous_hr(hr_day)
    assert oh.map_polar_continuous_hr({"heart_rates": [hr_day]}) == hr
    assert oh.map_polar_continuous_hr([hr_day]) == hr  # a bare list of day objects
    assert [s.value for s in hr] == [61, 62]
    assert hr[0].measured_at == datetime.datetime(2026, 10, 1, 23, 59, 59, tzinfo=datetime.UTC)
    assert hr[1].measured_at == datetime.datetime(2026, 10, 1, 0, 0, 1, tzinfo=datetime.UTC)
    # Each continuous sample is a clock on the provider date, not insertion-order rollover.
    spo2 = oh.map_polar_spo2(
        [
            {
                "test_status": "SPO2_TEST_INCONCLUSIVE_TOO_LOW_OVERALL_QUALITY",
                "test_time": 1790812800,
                "blood_oxygen_percent": 90,
                "heart_rate_variability_ms": 99,
            },
            {
                "source_device_id": "1111AAAA",
                "test_status": "SPO2_TEST_PASSED",
                "test_time": 1790812800,
                "time_zone_offset": 180,
                "average_heart_rate_bpm": 60,
                "blood_oxygen_percent": 98,
                "heart_rate_variability_ms": 42,
            },
        ]
    )
    assert [(s.metric_type, s.value, s.unit) for s in spo2] == [
        (MetricType.oxygen_saturation, 98, "%"),
        (MetricType.hrv, 42, "ms"),
    ]
    assert all(
        s.measured_at == datetime.datetime.fromtimestamp(1790812800, datetime.UTC) for s in spo2
    )
    body = oh.map_polar_body_temperature(
        [
            {
                "measurement_type": "TM_CORE_TEMPERATURE",
                "start_time": "2026-10-01T23:59:59+02:00",
                "samples": [
                    {"recording_time_delta_milliseconds": 2000, "temperature_celsius": 37.1}
                ],
            },
            {
                "measurement_type": "TM_SKIN_TEMPERATURE",
                "start_time": "2026-10-01T23:59:59+02:00",
                "samples": [{"recording_time_delta_milliseconds": 0, "temperature_celsius": 33.2}],
            },
            {"measurement_type": "TM_UNKNOWN", "samples": []},
        ]
    )
    assert body[0].metric_type == MetricType.temperature
    assert body[0].measured_at == datetime.datetime(2026, 10, 1, 22, 0, 1, tzinfo=datetime.UTC)
    assert (body[1].metric_type, body[1].custom_metric) == (MetricType.other, "skin_temperature")
    skin = oh.map_polar_sleep_skin_temperature(
        [
            {
                "sleep_date": "2026-10-02",
                "sleep_time_skin_temperature_celsius": 33.5,
                "deviation_from_baseline_celsius": -0.3,
            }
        ]
    )
    assert [(s.custom_metric, s.value, s.unit) for s in skin] == [
        ("skin_temperature", 33.5, "°C"),
        ("temperature_deviation", -0.3, "°C"),
    ]
    # On its own day in the Americas too, where midnight UTC is the evening before.
    assert {s.measured_at for s in skin} == {day_stamp(datetime.date(2026, 10, 2))}


def test_polar_body_temperature_official_naive_utc_example():
    samples = oh.map_polar_body_temperature(
        [
            {
                "source_device_id": "1111AAAA",
                "measurement_type": "TM_CORE_TEMPERATURE",
                "sensor_location": "SL_PROXIMAL",
                "start_time": "2023-10-20T04:00:00",
                "end_time": "2023-10-20T05:00:00",
                "modified_time": "2023-10-20T04:00:00",
                "samples": [
                    {"temperature_celsius": 36.5, "recording_time_delta_milliseconds": 123}
                ],
            }
        ]
    )
    assert len(samples) == 1
    assert (samples[0].metric_type, samples[0].value, samples[0].unit) == (
        MetricType.temperature,
        36.5,
        "°C",
    )
    assert samples[0].measured_at == datetime.datetime(
        2023, 10, 20, 4, 0, 0, 123000, tzinfo=datetime.UTC
    )


@pytest.mark.parametrize(
    "mapper,body",
    [
        ("map_polar_continuous_hr", "not-a-collection"),
        ("map_polar_continuous_hr", {"heart_rates": {}}),
        ("map_polar_continuous_hr", {"unexpected": "shape"}),
        ("map_polar_continuous_hr", {}),
        ("map_polar_continuous_hr", {"date": "2026-10-01"}),
        ("map_polar_continuous_hr", {"heart_rate_samples": []}),
        ("map_polar_continuous_hr", {"date": "2026-10-01", "heart_rate_samples": {}}),
        ("map_polar_spo2", {}),
        ("map_polar_body_temperature", None),
        ("map_polar_sleep_skin_temperature", {"sleep_date": "2026-10-01"}),
    ],
)
def test_polar_wrong_top_level_shape_fails_the_endpoint(mapper, body):
    with pytest.raises(ValueError):
        getattr(oh, mapper)(body)


def test_polar_malformed_rows_are_skipped_and_counted(caplog):
    good_day = {
        "date": "2026-10-01",
        "heart_rate_samples": [
            {"sample_time": "25:00:00", "heart_rate": 60},
            {"sample_time": "08:00:00", "heart_rate": 61},
        ],
    }
    hr = oh.map_polar_continuous_hr([None, {"date": "not-a-date"}, good_day])
    assert [s.value for s in hr] == [61]
    spo2 = oh.map_polar_spo2(
        [
            {"test_status": "SPO2_TEST_PASSED", "test_time": "soon", "blood_oxygen_percent": 97},
            {"test_status": "SPO2_TEST_PASSED", "test_time": 1, "blood_oxygen_percent": 98},
        ]
    )
    assert [s.value for s in spo2] == [98]
    body = oh.map_polar_body_temperature(
        [
            None,
            {"measurement_type": "TM_CORE_TEMPERATURE", "start_time": "x", "samples": []},
            {
                "measurement_type": "TM_CORE_TEMPERATURE",
                "start_time": "2026-10-01T00:00:00",
                "samples": [{"temperature_celsius": "warm"}, {"temperature_celsius": 36.6}],
            },
        ]
    )
    assert [s.value for s in body] == [36.6]
    skin = oh.map_polar_sleep_skin_temperature(
        [1, {"sleep_date": "2026-10-02", "sleep_time_skin_temperature_celsius": 33.5}]
    )
    assert [s.value for s in skin] == [33.5]
    messages = [r.getMessage() for r in caplog.records]
    for line in [
        "skipped 1 malformed Polar heart-rate sample row(s)",
        "skipped 2 malformed Polar heart-rate day row(s)",
        "skipped 1 malformed Polar SpO2 row(s)",
        "skipped 2 malformed Polar body temperature row(s)",
        "skipped 1 malformed Polar temperature sample row(s)",
        "skipped 1 malformed Polar sleep skin temperature row(s)",
    ]:
        assert line in messages


def test_polar_empty_and_null_fields_do_not_invent_values():
    assert oh.map_polar_continuous_hr({"heart_rates": []}) == []
    assert oh.map_polar_spo2([]) == []
    assert oh.map_polar_body_temperature([]) == []
    assert oh.map_polar_sleep_skin_temperature([{"sleep_date": "2026-10-01"}]) == []
    assert (
        oh.map_polar_spo2(
            [{"test_status": "SPO2_TEST_PASSED", "test_time": 1, "blood_oxygen_percent": None}]
        )
        == []
    )


@pytest.mark.parametrize("body", [{"unexpected": "shape"}, {}])
async def test_polar_unknown_hr_dict_records_a_fetch_failure(body):
    result = oh.FetchResult([], [])
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json=body))
    ) as client:
        await oh._isolate_subfetch(
            result.samples,
            client,
            "https://www.polaraccesslink.com/v3/users/continuous-heart-rate",
            "AT",
            None,
            oh.map_polar_continuous_hr,
            failures=result.failures,
            unavailable=result.unavailable,
            name="continuous-heart-rate",
            bounded=True,
        )
    assert result.samples == []
    assert result.failures == ["continuous-heart-rate"]
    assert result.unavailable == []


@pytest.mark.parametrize(
    "mapper,body,metric,value,unit,at,warning",
    [
        (
            "map_polar_spo2",
            [
                {
                    "test_status": "SPO2_TEST_PASSED",
                    "test_time": 10**30,
                    "blood_oxygen_percent": 97,
                },
                {
                    "test_status": "SPO2_TEST_PASSED",
                    "test_time": 1,
                    "blood_oxygen_percent": 98,
                },
            ],
            MetricType.oxygen_saturation,
            98,
            "%",
            datetime.datetime(1970, 1, 1, 0, 0, 1, tzinfo=datetime.UTC),
            "skipped 1 malformed Polar SpO2 row(s)",
        ),
        (
            "map_polar_body_temperature",
            [
                {
                    "measurement_type": "TM_CORE_TEMPERATURE",
                    "start_time": "2026-10-01T00:00:00",
                    "samples": [
                        {
                            "recording_time_delta_milliseconds": 10**30,
                            "temperature_celsius": 37.1,
                        },
                        {
                            "recording_time_delta_milliseconds": 1000,
                            "temperature_celsius": 36.6,
                        },
                    ],
                }
            ],
            MetricType.temperature,
            36.6,
            "°C",
            datetime.datetime(2026, 10, 1, 0, 0, 1, tzinfo=datetime.UTC),
            "skipped 1 malformed Polar temperature sample row(s)",
        ),
        (
            "map_polar_body_temperature",
            [
                {
                    "measurement_type": "TM_CORE_TEMPERATURE",
                    "start_time": "9999-12-31T23:59:59",
                    "samples": [
                        {
                            "recording_time_delta_milliseconds": 1000,
                            "temperature_celsius": 37.1,
                        }
                    ],
                },
                {
                    "measurement_type": "TM_CORE_TEMPERATURE",
                    "start_time": "2026-10-01T00:00:00",
                    "samples": [{"temperature_celsius": 36.6}],
                },
            ],
            MetricType.temperature,
            36.6,
            "°C",
            datetime.datetime(2026, 10, 1, tzinfo=datetime.UTC),
            "skipped 1 malformed Polar temperature sample row(s)",
        ),
    ],
    ids=["epoch-overflow", "timedelta-overflow", "datetime-addition-overflow"],
)
async def test_polar_numeric_time_overflow_is_a_row_error(
    mapper, body, metric, value, unit, at, warning, caplog
):
    map_body = getattr(oh, mapper)
    samples = map_body(body)
    assert [(s.metric_type, s.value, s.unit, s.measured_at) for s in samples] == [
        (metric, value, unit, at)
    ]
    assert [r.getMessage() for r in caplog.records] == [warning]
    caplog.clear()
    result = oh.FetchResult([], [])
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json=body))
    ) as client:
        await oh._isolate_subfetch(
            result.samples,
            client,
            "https://www.polaraccesslink.com/v3/users/biosensing/test",
            "AT",
            None,
            map_body,
            failures=result.failures,
            unavailable=result.unavailable,
            name="biosensing",
            bounded=True,
        )
    assert result.samples == samples
    assert (result.failures, result.unavailable) == ([], [])
    assert [r.getMessage() for r in caplog.records] == [warning]


def assert_empty_reads(result):
    assert (result.samples, result.failures, result.unavailable) == ([], [], [])
    assert result.nights == [] and result.workouts == [] and result.route_hints == {}


def assert_one_bad_endpoint(result, name):
    assert (result.samples, result.failures, result.unavailable) == ([], [name], [])
    assert result.nights == [] and result.workouts == []


def assert_activity_requests(calls, paths, point_calls):
    activity_requests = [r for r in calls if r.url.path not in paths]
    assert [r.url.path for r in activity_requests] == ["/v3/users/sleep", "/v3/exercises"]
    assert all(dict(r.url.params) == {} for r in activity_requests)  # never route=true
    assert len(calls) == len(point_calls) + 2


async def test_polar_skin_temperature_keeps_only_the_days_of_the_sync():
    """Without dates Polar answers with 28 nights: an older one would come back once deleted."""

    def handler(request):
        if not request.url.path.endswith("/skintemperature"):
            return httpx.Response(204)
        nights = ["2026-01-08", "2026-01-29", "2026-02-02"]
        return httpx.Response(
            200, json=[{"sleep_date": d, "deviation_from_baseline_celsius": 0.1} for d in nights]
        )

    until = datetime.datetime(2026, 2, 1, 19, tzinfo=datetime.UTC)  # 2 February in Auckland
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        since = until - datetime.timedelta(days=3)
        result = await oh.fetch_readings(client, "polar", "AT", since, until)
    days = [s.measured_at.date().isoformat() for s in result.samples]
    assert days == ["2026-01-29", "2026-02-02"]


@pytest.mark.parametrize("empty_status", [200, 204])
async def test_polar_empty_reads_are_complete_and_bounded(empty_status):
    calls = []

    def handler(request):
        calls.append(request)
        assert request.headers["Accept-Encoding"] == "identity"
        assert request.headers["Authorization"] == "Bearer AT"
        return httpx.Response(empty_status, content=b"")

    start = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)
    end = start + datetime.timedelta(days=56)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await oh.fetch_readings(client, "polar", "AT", start, end)
    assert_empty_reads(result)
    paths = [
        "/v3/users/continuous-heart-rate",
        "/v3/users/biosensing/spo2",
        "/v3/users/biosensing/bodytemperature",
        "/v3/users/biosensing/skintemperature",
    ]
    point_calls = [r for r in calls if r.url.path in paths]
    assert len(point_calls) == 12  # 3 inclusive chunks for each of the 4 point endpoints
    for path in paths:
        endpoint_calls = [r for r in point_calls if r.url.path == path]
        last = ("2026-02-26", "2026-02-26")
        if path.endswith("skintemperature"):
            last = (None, None)  # Polar's own last 28 days: today where the person is
        assert [(r.url.params.get("from"), r.url.params.get("to")) for r in endpoint_calls] == [
            ("2026-01-01", "2026-01-28"),
            ("2026-01-29", "2026-02-25"),
            last,
        ]
    assert_activity_requests(calls, paths, point_calls)


@pytest.mark.parametrize(
    "path,name",
    [
        ("/v3/users/continuous-heart-rate", "continuous-heart-rate"),
        ("/v3/users/biosensing/spo2", "spo2"),
        ("/v3/users/biosensing/bodytemperature", "body-temperature"),
        ("/v3/users/biosensing/skintemperature", "sleep-skin-temperature"),
    ],
)
@pytest.mark.parametrize(
    "status,content",
    [
        (200, b'{"heart_rates": [], "heart_rates": []}'),
        (200, b"x" * (oh.DATA_MAX_BYTES + 1)),
        (403, b""),  # Polar: "User has not accepted all mandatory consents" (not scope-optional)
        (429, b""),
        (500, b""),
    ],
    ids=["duplicate-json", "oversize", "forbidden", "rate-limited", "server-error"],
)
async def test_polar_bad_endpoint_is_partial_not_fatal(path, name, status, content):
    def handler(request):
        if request.url.path == path:
            return httpx.Response(status, content=content)
        return httpx.Response(204)

    start = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await oh._fetch_polar(client, "AT", start, start)
    assert_one_bad_endpoint(result, name)


async def test_polar_data_reads_accept_bodies_above_the_registration_cap():
    big = json.dumps(
        [
            {
                "sleep_date": "2026-01-01",
                "sleep_time_skin_temperature_celsius": 33.5,
                "pad": "x" * (2 * 1024 * 1024),
            }
        ]
    ).encode()

    def handler(request):
        if request.url.path.endswith("/skintemperature"):
            return httpx.Response(200, content=big)
        return httpx.Response(204)

    start = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await oh._fetch_polar(client, "AT", start, start)
    assert result.failures == []
    assert [s.value for s in result.samples] == [33.5]


async def test_polar_one_bad_row_does_not_hold_the_cursor():
    def handler(request):
        if request.url.path.endswith("/skintemperature"):
            return httpx.Response(
                200,
                json=[1, {"sleep_date": "2026-01-01", "sleep_time_skin_temperature_celsius": 33.5}],
            )
        return httpx.Response(204)

    start = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await oh._fetch_polar(client, "AT", start, start)
    assert result.failures == []
    assert [s.value for s in result.samples] == [33.5]


@pytest.mark.asyncio
@pytest.mark.parametrize("fail_second_page", [False, True])
async def test_strava_pages_more_than_100_and_retains_partial_window(fail_second_page):
    requests = []
    start = datetime.datetime(2026, 10, 1, tzinfo=datetime.UTC)
    end = start + datetime.timedelta(days=1)

    def handler(request):
        requests.append(request)
        assert request.url.host == "www.strava.com"
        assert request.url.path == "/api/v3/athlete/activities"
        assert request.url.params["after"] == str(int(start.timestamp()))
        assert request.url.params["before"] == str(int(end.timestamp()))
        page = int(request.url.params["page"])
        if page == 2 and fail_second_page:
            return httpx.Response(500)
        rows = (
            [_activity_at(i, start) for i in range(1, 101)]
            if page == 1
            else [_activity_at(101, start)]
        )
        return httpx.Response(200, json=rows)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await oh._fetch_strava(client, "AT", start, end)
    assert len(requests) == 2
    assert len(result.workouts) == (100 if fail_second_page else 101)
    assert result.failures == (["activities"] if fail_second_page else [])
    assert len({w.external_id for w in result.workouts}) == len(result.workouts)
    assert result.gps == {w.external_id for w in result.workouts}


@pytest.mark.parametrize("bad", [None, {"elapsed_time": 10**100}], ids=["non-dict", "overflow"])
async def test_strava_bad_activity_is_counted_without_failing_the_page(bad, caplog):
    start = datetime.datetime(2026, 10, 1, tzinfo=datetime.UTC)
    valid = {"id": 2, "start_date": start.isoformat(), "elapsed_time": 60}
    if isinstance(bad, dict):
        bad = {**valid, **bad, "id": 1}

    def handler(request):
        return httpx.Response(200, json=[bad, valid])

    caplog.set_level("INFO", logger="dossiermd.oauth_health")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await oh._fetch_strava(client, "AT", start, start + datetime.timedelta(days=1))
    activities = result.workouts
    assert len(activities) == 1
    assert activities[0].start == start
    assert activities[0].end == start + datetime.timedelta(seconds=60)
    assert result.failures == []
    skipped = [r for r in caplog.records if "skipped" in r.getMessage()]
    assert [r.getMessage() for r in skipped] == ["skipped 1 malformed Strava activities"]


async def test_strava_full_page_with_bad_entries_still_fetches_the_next_page(caplog):
    start = datetime.datetime(2026, 10, 1, tzinfo=datetime.UTC)
    pages = []

    def handler(request):
        page = int(request.url.params["page"])
        pages.append(page)
        valid = {"id": page, "start_date": start.isoformat(), "elapsed_time": 60}
        return httpx.Response(200, json=[None] * 99 + [valid] if page == 1 else [valid])

    caplog.set_level("INFO", logger="dossiermd.oauth_health")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await oh._fetch_strava(client, "AT", start, start + datetime.timedelta(days=1))
    activities = result.workouts
    assert len(activities) == 2
    assert pages == [1, 2]
    assert result.failures == []
    skipped = [r for r in caplog.records if "skipped" in r.getMessage()]
    assert [r.getMessage() for r in skipped] == ["skipped 99 malformed Strava activities"]


@pytest.mark.parametrize("body", [{}, None, 3, "invalid"])
async def test_strava_non_list_page_body_holds_the_window(body):
    start = datetime.datetime(2026, 10, 1, tzinfo=datetime.UTC)

    def handler(request):
        return httpx.Response(200, content=json.dumps(body).encode())

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await oh._fetch_strava(client, "AT", start, start + datetime.timedelta(days=1))
    activities = result.workouts
    assert activities == []
    assert result.failures == ["activities"]


@pytest.mark.parametrize("status", [204, 200], ids=["204", "empty-body"])
@pytest.mark.parametrize("full_first_page", [False, True], ids=["first-page", "later-page"])
async def test_strava_empty_page_finishes_pagination_without_failure(status, full_first_page):
    start = datetime.datetime(2026, 10, 1, tzinfo=datetime.UTC)
    pages = []

    def handler(request):
        page = int(request.url.params["page"])
        pages.append(page)
        if full_first_page and page == 1:
            return httpx.Response(
                200,
                json=[
                    {
                        "id": i,
                        "start_date": (start + datetime.timedelta(seconds=i)).isoformat(),
                        "elapsed_time": 60,
                    }
                    for i in range(1, 101)
                ],
            )
        return httpx.Response(status, content=b"")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await oh._fetch_strava(client, "AT", start, start + datetime.timedelta(days=1))
    activities = result.workouts
    assert len(activities) == (100 if full_first_page else 0)
    assert result.failures == []
    assert pages == ([1, 2] if full_first_page else [1])


async def test_strava_later_json_null_page_retains_activities_and_holds_the_window():
    start = datetime.datetime(2026, 10, 1, tzinfo=datetime.UTC)
    pages = []

    def handler(request):
        page = int(request.url.params["page"])
        pages.append(page)
        if page == 1:
            return httpx.Response(
                200,
                json=[
                    {"id": i, "start_date": start.isoformat(), "elapsed_time": 60}
                    for i in range(1, 101)
                ],
            )
        return httpx.Response(200, content=b"null")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await oh._fetch_strava(client, "AT", start, start + datetime.timedelta(days=1))
    activities = result.workouts
    assert len(activities) == 100
    assert result.failures == ["activities"]
    assert pages == [1, 2]


def strava_activity(activity_id=1, **changes):
    # SummaryActivity shape from GET /athlete/activities. It has no "calories" field.
    return {
        "id": activity_id,
        "name": "Evening ride",
        "sport_type": "Ride",
        "start_date": "2026-10-04T23:30:00Z",
        "start_date_local": "2026-10-05T01:30:00Z",
        "utc_offset": 7200,
        "elapsed_time": 3600,
        "moving_time": 1800,
        "distance": 12000.0,
        "total_elevation_gain": 180.0,
        "average_heartrate": 123.4,
        "max_heartrate": 165,
        "kilojoules": 900.0,
        "map": {"summary_polyline": "abc"},
        "trainer": False,
        "manual": False,
        **changes,
    }


@pytest.mark.parametrize("sport", ["EMountainBikeRide", "Velomobile", "Handcycle"])
def test_strava_extra_cycling_types(sport):
    assert oh.map_strava_sport(sport) == "cycling"


@pytest.mark.parametrize("use_local", [True, False])
def test_strava_local_day_identity_and_summary(use_local):
    a = strava_activity(sport_type="FutureRide", type="Ride")
    if not use_local:
        a.pop("start_date_local")
    w = oh.map_strava_workout(a)
    assert w.external_id == "strava:1"
    assert performed_on(w) == datetime.date(2026, 10, 5)
    assert w.tz_offset_min == 120
    assert w.start == datetime.datetime(2026, 10, 4, 23, 30, tzinfo=datetime.UTC)
    assert w.end - w.start == datetime.timedelta(seconds=3600)
    assert (w.moving_seconds, w.elapsed_seconds) == (1800, 3600)
    assert w.activity_type == "cycling"  # legacy `type` rescues an unknown sport_type
    assert (w.distance_m, w.elevation_gain_m, w.avg_hr, w.max_hr) == (12000.0, 180.0, 123, 165)
    assert w.calories is None  # not in SummaryActivity; kilojoules is work, not energy burned
    assert w.route_points is None and w.route_truncated is False


def test_strava_local_clock_wins_and_negative_offsets():
    w = oh.map_strava_workout(
        strava_activity(
            start_date="2026-10-05T01:30:00Z",
            start_date_local="2026-10-04T20:30:00Z",
            utc_offset=None,
        )
    )
    assert w.tz_offset_min == -300 and performed_on(w) == datetime.date(2026, 10, 4)
    w = oh.map_strava_workout(
        strava_activity(
            start_date="2026-10-05T01:30:00Z",
            start_date_local=None,
            utc_offset=-18000,
        )
    )
    assert w.tz_offset_min == -300 and performed_on(w) == datetime.date(2026, 10, 4)


def test_strava_missing_moving_is_not_elapsed_and_bad_numbers_are_dropped():
    w = oh.map_strava_workout(
        strava_activity(
            moving_time=None,
            distance=float("nan"),
            average_heartrate=-1,
            max_heartrate=True,
        )
    )
    assert w.moving_seconds is None and w.elapsed_seconds == 3600
    assert w.distance_m is None and w.avg_hr is None and w.max_hr is None


@pytest.mark.parametrize(
    "changes",
    [
        {"id": None},
        {"id": "12"},
        {"id": True},
        {"id": -4},
        {"start_date": "bad"},
        {"start_date": 5},
        {"start_date": "2026-10-04T23:30:00"},
        {"elapsed_time": 0},
        {"elapsed_time": None},
        {"elapsed_time": 10**18},
        {"elapsed_time": 10**400},  # int too large for a float must not raise OverflowError
        {"start_date_local": "2026-10-07T01:30:00Z"},  # a 26-hour "offset" is not a clock
        {"sport_type": ["Ride"], "type": None, "name": 7, "start_date_local": 3},
    ],
)
def test_strava_malformed_summary_is_skipped_or_sanitised(changes):
    w = oh.map_strava_workout(strava_activity(**changes))
    if "sport_type" in changes:  # non-string optional fields degrade, they don't abort
        assert w is not None and w.activity_type == "other" and w.title is None
        assert w.tz_offset_min == 120
    else:
        assert w is None


@pytest.mark.parametrize(
    "changes,expected",
    [
        ({}, True),
        ({"map": {"summary_polyline": ""}}, False),
        ({"map": {"summary_polyline": "  "}}, False),
        ({"map": None}, False),
        ({"map": "abc"}, False),
        ({"trainer": True}, False),
        ({"manual": True}, False),
        # Virtual activities (Zwift and friends) carry a polyline of a virtual world.
        ({"sport_type": "VirtualRide"}, False),
        ({"sport_type": "VirtualRun"}, False),
        ({"sport_type": None, "type": "VirtualRide"}, False),
    ],
)
def test_strava_gps_hint(changes, expected):
    assert oh._strava_gps_hint(strava_activity(**changes)) is expected


def test_strava_points_rejects_malformed_streams_and_sanitises_points():
    # The client classifies malformed envelopes as transient enrichment errors.
    with pytest.raises(ValueError, match="malformed Strava streams"):
        oh._strava_points({"latlng": [[51.5, -0.1]], "time": "x"}, 0.0)
    with pytest.raises(ValueError, match="malformed Strava streams"):
        oh._strava_points({"latlng": {"data": "nope"}}, 0.0)
    pts = oh._strava_points(
        {
            "latlng": {
                "data": [[51.5, -0.1], [True, 0], [91.0, 0.0], [float("nan"), 0], "x", [51.6, -0.2]]
            },
            "time": {"data": [0, 1, 2, 3, 4, float("inf")]},
            "altitude": {"data": [10, 11, 12, 13, 14, "high"]},
            "heartrate": {"data": [120, 121, 122, 123, 124, True]},
        },
        1000.0,
    )
    assert pts == [
        {"lat": 51.5, "lng": -0.1, "t": 1000.0, "ele": 10.0, "hr": 120},
        {"lat": 51.6, "lng": -0.2},
    ]


@pytest.mark.parametrize(
    "changes,expected",
    [
        ({"moving_time": 2_147_483_647, "elapsed_time": 2_147_483_647}, 2_147_483_647),
        ({"moving_time": 2_147_483_648, "elapsed_time": 2_147_483_648}, None),
        ({"moving_time": 3601}, None),
        ({"moving_time": None}, None),
        ({"moving_time": 0}, 0),
        ({"moving_time": -1}, None),
        ({"moving_time": float("nan")}, None),
        ({"moving_time": float("inf")}, None),
        ({"moving_time": 10**400}, None),
        ({"moving_time": True}, None),
    ],
    ids=[
        "integer-limit-kept",
        "integer-limit-exceeded",
        "moving-exceeds-elapsed",
        "missing",
        "zero-kept",
        "negative",
        "nan",
        "infinite",
        "float-overflow",
        "boolean",
    ],
)
def test_strava_missing_or_invalid_moving_time_is_sanitised(changes, expected):
    w = oh.map_strava_workout(strava_activity(**changes))
    assert w is not None
    assert w.moving_seconds == expected
    assert w.elapsed_seconds == changes.get("elapsed_time", 3600)


def _activity_at(i, start):
    return strava_activity(
        i,
        start_date=(start + datetime.timedelta(seconds=i)).isoformat(),
        start_date_local=None,
        utc_offset=0,
    )


@pytest.mark.asyncio
async def test_strava_malformed_items_are_skipped_not_failures():
    start = datetime.datetime(2026, 10, 1, tzinfo=datetime.UTC)
    end = start + datetime.timedelta(days=1)
    body = [
        _activity_at(1, start),
        "junk",
        {"id": None},
        _activity_at(1, start),
        _activity_at(2, start) | {"trainer": True},
        _activity_at(3, start + datetime.timedelta(days=5)),
    ]  # outside the window

    def handler(request):
        return httpx.Response(200, json=body)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await oh._fetch_strava(client, "AT", start, end)
    assert [w.external_id for w in result.workouts] == ["strava:1", "strava:2"]
    assert result.gps == {"strava:1"}
    assert result.failures == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "response,failed",
    [
        (httpx.Response(204), False),
        (httpx.Response(200, json={"message": "not a list"}), True),
        (httpx.Response(200, content=b"{not json"), True),
        (httpx.Response(429, json={"message": "Rate Limit Exceeded"}), True),
        (httpx.Response(503), True),
        (httpx.Response(404, json={"message": "Record Not Found"}), True),  # not "empty" for a list
        (httpx.Response(403, json={"message": "Forbidden"}), True),  # not scope-optional
    ],
)
async def test_strava_list_failures_follow_the_contract(response, failed):
    def handler(request):
        return response

    start = datetime.datetime(2026, 10, 1, tzinfo=datetime.UTC)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await oh._fetch_strava(client, "AT", start, start + datetime.timedelta(days=1))
    assert result.workouts == []
    assert result.failures == (["activities"] if failed else [])


@pytest.mark.asyncio
async def test_strava_list_401_propagates():
    def handler(request):
        return httpx.Response(401, json={"message": "Authorization Error"})

    start = datetime.datetime(2026, 10, 1, tzinfo=datetime.UTC)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(oh.OAuthUnauthorized):
            await oh._fetch_strava(client, "AT", start, start + datetime.timedelta(days=1))


@pytest.mark.asyncio
async def test_strava_page_cap_is_a_failure_not_a_loop(monkeypatch):
    monkeypatch.setattr(oh, "_STRAVA_MAX_PAGES", 2)
    start = datetime.datetime(2026, 10, 1, tzinfo=datetime.UTC)
    pages = []

    def handler(request):
        page = int(request.url.params["page"])
        pages.append(page)
        return httpx.Response(200, json=[_activity_at(page * 1000 + i, start) for i in range(100)])

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await oh._fetch_strava(client, "AT", start, start + datetime.timedelta(days=1))
    assert pages == [1, 2]
    assert result.failures == ["activities"] and len(result.workouts) == 200


_AT = "2026-03-01T08:00:00+00:00"
_DAY = "2026-03-01"


@pytest.mark.parametrize(
    ("mapper", "wrap", "good", "bad"),
    [
        (
            oh.map_withings,
            lambda rows: {"body": {"measuregrps": rows}},
            {"date": 1709280000, "measures": [{"type": 11, "value": 62, "unit": 0}]},
            [
                {"date": "soon", "measures": [{"type": 11, "value": 63, "unit": 0}]},
                {"date": 10**18, "measures": [{"type": 11, "value": 63, "unit": 0}]},
                {"date": 10**30, "measures": [{"type": 11, "value": 63, "unit": 0}]},
                {"measures": [{"type": 11, "value": 63, "unit": 0}]},  # never stamped 1970
            ],
        ),
        (
            oh.map_oura_heartrate,
            lambda rows: {"data": rows},
            {"timestamp": _AT, "bpm": 60},
            [
                {"timestamp": _AT, "bpm": "fast"},
                {"timestamp": 5, "bpm": 61},
                {"timestamp": "0001-01-01T00:00:00+05:00", "bpm": 61},  # no UTC form
            ],
        ),
        (
            oh.map_oura_activity,
            lambda rows: {"data": rows},
            {"day": _DAY, "steps": 4000},
            [{"day": _DAY, "steps": {}}, {"day": _DAY, "steps": True}, {"day": 7, "steps": 1}],
        ),
        (
            oh.map_oura_spo2,
            lambda rows: {"data": rows},
            {"day": _DAY, "spo2_percentage": {"average": 97.5}},
            [{"day": _DAY, "spo2_percentage": {"average": "n/a"}}, {"spo2_percentage": 97}],
        ),
        (
            oh.map_oura_readiness,
            lambda rows: {"data": rows},
            {"day": _DAY, "temperature_deviation": -0.2},
            [{"day": _DAY, "temperature_deviation": "nan"}],
        ),
        (
            oh.map_dexcom,
            lambda rows: {"records": rows},
            {"systemTime": "2026-03-01T08:00:00", "value": 105, "unit": "mg/dL"},
            [{"systemTime": "2026-03-01T08:05:00", "value": "High"}],
        ),
    ],
)
def test_one_malformed_row_costs_only_itself(mapper, wrap, good, bad, caplog):
    for row in [*bad, "not a row"]:
        caplog.clear()
        skipped: list[str] = []
        with oh._watch_skipped("endpoint", skipped):
            assert len(mapper(wrap([good, row, good]))) == 2
        assert skipped == ["endpoint"]
        assert [r.getMessage()[:19] for r in caplog.records] == ["skipped 1 malformed"]
    with pytest.raises(ValueError, match="collection"):
        mapper(wrap("not a list"))


def test_map_withings_keeps_the_good_measures_of_a_group_with_a_bad_one():
    measures = [{"type": 11, "value": 62, "unit": 0}, "odd", {"type": 54, "value": "x"}]
    samples = oh.map_withings({"measuregrps": [{"date": 1709280000, "measures": measures}]})
    assert [(s.metric_type, s.value) for s in samples] == [(MetricType.heart_rate, 62)]
