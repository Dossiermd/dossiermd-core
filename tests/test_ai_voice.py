"""The voice sidecar loads one model even across warm-up and the first clip."""

import concurrent.futures
import sys
import threading
from types import SimpleNamespace

import pytest

from tests.test_ai_sidecar_credentials import _load


def test_whisper_warmup_and_first_clip_share_one_model(monkeypatch):
    sidecar = _load(monkeypatch)
    entered = threading.Event()
    release = threading.Event()
    second_started = threading.Event()
    duplicate_load = threading.Event()
    loads = []

    def model(*args, **kwargs):
        instance = object()
        loads.append(instance)
        if len(loads) > 1:
            duplicate_load.set()
        entered.set()
        assert release.wait(5)
        return instance

    monkeypatch.setitem(sys.modules, "faster_whisper", SimpleNamespace(WhisperModel=model))
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        warmup = pool.submit(sidecar._whisper)
        assert entered.wait(5)

        def first_clip():
            second_started.set()
            return sidecar._whisper()

        clip = pool.submit(first_clip)
        assert second_started.wait(5)
        duplicate_load.wait(0.1)
        release.set()
        assert warmup.result() is clip.result()
    assert len(loads) == 1


def test_whisper_failure_is_reported_and_a_successful_retry_clears_it(monkeypatch):
    sidecar = _load(monkeypatch)
    now = [1000.0]
    monkeypatch.setattr(sidecar, "monotonic", lambda: now[0], raising=False)

    def missing(*args, **kwargs):
        raise RuntimeError("model absent")

    monkeypatch.setitem(sys.modules, "faster_whisper", SimpleNamespace(WhisperModel=missing))
    with pytest.raises(RuntimeError):
        sidecar._whisper()
    assert sidecar.health()["transcription"] is False
    monkeypatch.setitem(
        sys.modules, "faster_whisper", SimpleNamespace(WhisperModel=lambda *a, **k: object())
    )
    now[0] += 60
    sidecar._whisper()
    assert sidecar.health()["transcription"] is True


def test_whisper_repeated_failures_wait_for_backoff(monkeypatch):
    sidecar = _load(monkeypatch)
    now = [1000.0]
    monkeypatch.setattr(sidecar, "monotonic", lambda: now[0], raising=False)
    loads = []

    def missing(*args, **kwargs):
        loads.append(now[0])
        raise RuntimeError("model absent")

    monkeypatch.setitem(sys.modules, "faster_whisper", SimpleNamespace(WhisperModel=missing))
    for at in (1000.0, 1001.0, 1059.9, 1060.0, 1119.9, 1120.0):
        now[0] = at
        with pytest.raises(RuntimeError):
            sidecar._whisper()
        assert sidecar.health()["transcription"] is False
    assert loads == [1000.0, 1060.0, 1120.0]


def test_health_retry_and_first_clip_share_one_model(monkeypatch):
    sidecar = _load(monkeypatch)
    now = [1000.0]
    monkeypatch.setattr(sidecar, "monotonic", lambda: now[0], raising=False)
    entered = threading.Event()
    release = threading.Event()
    loads = []
    instance = object()

    def model(*args, **kwargs):
        loads.append(now[0])
        if len(loads) == 1:
            raise RuntimeError("temporary load failure")
        entered.set()
        assert release.wait(5)
        return instance

    monkeypatch.setitem(sys.modules, "faster_whisper", SimpleNamespace(WhisperModel=model))
    with pytest.raises(RuntimeError):
        sidecar._whisper()
    now[0] += 60
    assert sidecar.health()["transcription"] is False
    try:
        assert entered.wait(1)
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            clip = pool.submit(sidecar._whisper)
            health = pool.submit(sidecar.health)
            assert health.result(timeout=1)["transcription"] is False
            release.set()
            assert clip.result(timeout=5) is instance
        assert sidecar.health()["transcription"] is True
        assert loads == [1000.0, 1060.0]
    finally:
        release.set()
