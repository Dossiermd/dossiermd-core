"""The Prometheus endpoint: off by default, on a port of its own, and nothing about a person."""

from __future__ import annotations

import datetime
import re
import signal

import httpx
import pytest
from pydantic import SecretStr

from app import db
from app.config import Settings, get_settings
from app.main import app as api
from app.models.metric_snapshot import MetricSnapshot
from app.observability import exporter
from app.observability.metrics import Metrics
from app.services.observability import capture_snapshot

TOKEN = "metrics-test-token-0123456789abcdef"  # noqa: S105 — synthetic
AUTH = {"Authorization": f"Bearer {TOKEN}"}
LINE = re.compile(r'[a-z_]+(\{[a-z]+="[^"\n]*"(,[a-z]+="[^"\n]*")*\})? [0-9.e+-]+')


@pytest.fixture
def token(monkeypatch):
    monkeypatch.setattr(get_settings(), "metrics_token", SecretStr(TOKEN))


def _client():
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=exporter.exporter), base_url="http://worker:9464"
    )


def _metrics(requests: int = 3) -> Metrics:
    metrics = Metrics()
    metrics.incr("http_requests|2xx", requests)
    metrics.incr("http_requests|5xx")
    metrics.observe("http_request_ms", 1500)
    metrics.observe("http_request_ms", 500)
    metrics.incr("job|tick_reminders", 2)
    metrics.incr("job_failed|tick_reminders")
    metrics.observe("job_ms|tick_reminders", 250)
    metrics.incr("job_locked|record")
    return metrics


async def _save(role: str, process: str, metrics: Metrics, *, age_s: float = 0, **extra) -> None:
    async with db.SessionLocal() as session:
        session.add(
            MetricSnapshot(
                role=role,
                captured_at=datetime.datetime.now(datetime.UTC) - datetime.timedelta(seconds=age_s),
                payload={"process": process, "metrics": metrics.snapshot(), **extra},
            )
        )
        await session.commit()


async def _scrape() -> str:
    async with _client() as http:
        response = await http.get("/metrics", headers=AUTH)
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/plain; version=0.0.4")
    assert response.headers["cache-control"] == "no-store"
    return response.text


async def test_off_by_default_nothing_listens(client):
    assert get_settings().metrics_token.get_secret_value() == ""
    assert exporter.start(0) is None
    async with _client() as http:  # nor would the app answer if something served it
        for headers in ({}, {"Authorization": "Bearer "}, AUTH):
            assert (await http.get("/metrics", headers=headers)).status_code == 401


async def test_the_api_has_no_metrics_route(client, token):
    assert not [r for r in api.routes if "metrics" in getattr(r, "path", "").split("/")]
    for path in ("/metrics", "/api/metrics", "/v1/metrics"):
        assert (await client.get(path, headers=AUTH)).status_code in (401, 404)


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": f"Bearer {TOKEN}x"},
        {"Authorization": f"Basic {TOKEN}"},
        {"Authorization": TOKEN},
        {"Authorization": b"Bearer \xff\xfe"},
    ],
)
async def test_without_the_token_it_says_nothing(client, token, headers):
    await _save("api", "a:1", _metrics())
    async with _client() as http:
        response = await http.get("/metrics", headers=headers, params={"token": TOKEN})
    assert (response.status_code, response.content) == (401, b"")
    assert response.headers["www-authenticate"] == "Bearer"


async def test_each_process_has_its_own_series_from_its_newest_figures(client, token):
    await _save("api", "a:1", _metrics(1), age_s=70)
    await _save("api", "a:1", _metrics(5), age_s=10)
    await _save("api", "a:2", _metrics(7), age_s=20, redis={"queue_depth": 9})
    await _save("api", "gone:1", _metrics(), age_s=600)
    await _save("worker", "w:1", _metrics(), age_s=5, redis={"queue_depth": 4})
    body = await _scrape()
    api_1 = '{process="a:1",role="api"'
    lines = body.splitlines()
    assert f'dossiermd_http_requests_total{api_1},status="2xx"}} 5.0' in lines
    assert 'dossiermd_http_requests_total{process="a:2",role="api",status="2xx"} 7.0' in lines
    assert f"dossiermd_http_request_duration_seconds_sum{api_1}}} 2.0" in lines
    assert f"dossiermd_http_request_duration_seconds_count{api_1}}} 2.0" in lines
    assert f'dossiermd_jobs_failed_total{api_1},job="tick_reminders"}} 1.0' in lines
    assert f'dossiermd_job_duration_seconds_sum{api_1},job="tick_reminders"}} 0.25' in lines
    assert f'dossiermd_jobs_locked_total{api_1},kind="record"}} 1.0' in lines
    assert "dossiermd_queue_depth 4" in lines
    assert "gone:1" not in body
    assert len(lines) == len(set(lines))
    assert all(line.startswith("# ") or LINE.fullmatch(line) for line in lines)


async def test_a_first_failure_is_an_increase(client, token):
    metrics = Metrics()
    metrics.incr("job|tick_reminders")
    await _save("api", "a:1", metrics)
    lines = (await _scrape()).splitlines()
    own = 'process="a:1",role="api"'
    assert f'dossiermd_http_requests_total{{{own},status="5xx"}} 0' in lines
    assert f'dossiermd_jobs_failed_total{{{own},job="tick_reminders"}} 0' in lines


async def test_a_snapshot_of_the_build_before_costs_only_its_durations(client, token):
    async with db.SessionLocal() as session:
        old = {"counters": {"http_requests|2xx": 4}, "histograms": {"http_request_ms": {"avg": 2}}}
        session.add(MetricSnapshot(role="api", payload={"metrics": old}))
        await session.commit()
    body = await _scrape()
    assert 'dossiermd_http_requests_total{process="",role="api",status="2xx"} 4' in body
    assert "duration_seconds" not in body


async def test_only_listed_figures_leave(client, token):
    metrics = _metrics()
    metrics.incr("job|person@example.com")
    metrics.incr("job_locked|Glucose for Ada")
    metrics.observe("job_ms|/families/1", 5)
    metrics.incr("person@example.com")
    metrics.incr("http_requests|person@example.com")
    metrics.incr("route_total|/families/{family_id}/cycle")
    metrics.observe("route_ms|/families/{family_id}/cycle", 5)
    metrics.incr("auth.failure.password_login")
    metrics.incr("assistant_chat_total")
    metrics.incr("record_explanations.accepted|lab|ok")
    await _save("api", "a:1", metrics, db={"top_tables": [{"name": "cycle_logs", "rows": 3}]})
    body = "\n".join(line for line in (await _scrape()).splitlines() if line[0] != "#")
    for hidden in ("example", "Ada", "Glucose", "famil", "cycle", "auth", "assistant", "explan"):
        assert hidden not in body, hidden


async def test_a_real_snapshot_names_its_process(client, token):
    async with db.SessionLocal() as session:
        await capture_snapshot(session, db.engine, "worker")
        await session.commit()
    assert re.search(
        r'dossiermd_process_uptime_seconds\{process="[^"]+:\d+",role="worker"\}', (await _scrape())
    )


def test_a_short_token_refuses_to_start():
    base = {
        "master_key": get_settings().master_key,
        "jwt_secret": get_settings().jwt_secret,
        "_env_file": None,
    }
    with pytest.raises(RuntimeError, match="DM_METRICS_TOKEN must be at least 32") as refused:
        Settings(metrics_token="short-token", **base).validate_for_production()
    assert "short-token" not in str(refused.value)
    Settings(metrics_token=TOKEN, **base).validate_for_production()


async def test_the_listener_runs_beside_the_worker_and_stops(client, token):
    handlers = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)}
    running = exporter.start(0)
    assert running is not None
    port = running.address[1]
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", trust_env=False) as http:
        answer = await http.get("/metrics", headers=AUTH)
        assert (answer.status_code, "server" in answer.headers) == (200, False)
        assert (await http.get("/")).status_code == 404
        assert {sig: signal.getsignal(sig) for sig in handlers} == handlers
        assert exporter.start(port) is None  # a taken port never stops the worker
        await running.stop()
        with pytest.raises(httpx.HTTPError):
            await http.get("/metrics", headers=AUTH)
