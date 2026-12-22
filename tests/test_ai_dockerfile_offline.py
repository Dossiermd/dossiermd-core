"""Packaging invariant for the AI sidecar image (ai/Dockerfile).

The sidecar pre-downloads its embedding + Whisper models at BUILD time so the running
container needs no network (privacy posture + no-egress deploys). For that to hold, the
image must force huggingface_hub/transformers OFFLINE at runtime — otherwise the first
/embed in a locked-down deploy stalls on the ~10s HF revision-check HEAD and fails
reindex_family_job (observed on staging: "2 runs, 2 failed, p95 10,117ms").

The flags MUST come AFTER the build-time model downloads (those legitimately need the
network); setting them earlier would break the build. This test pins both facts.
"""

from __future__ import annotations

from pathlib import Path

DOCKERFILE = Path(__file__).resolve().parents[1] / "ai" / "Dockerfile"


def _line_of(needle: str, lines: list[str]) -> int:
    for i, line in enumerate(lines):
        if needle in line:
            return i
    raise AssertionError(f"expected {needle!r} in ai/Dockerfile, not found")


def test_ai_image_enforces_offline_after_model_downloads():
    lines = DOCKERFILE.read_text().splitlines()

    hf_offline = _line_of("HF_HUB_OFFLINE=1", lines)
    tf_offline = _line_of("TRANSFORMERS_OFFLINE=1", lines)

    # The two build-time downloads that legitimately need the network.
    embed_dl = _line_of("SentenceTransformer(", lines)
    whisper_dl = _line_of("WhisperModel(", lines)

    # Offline enforcement must sit strictly after BOTH downloads, or the build breaks.
    last_download = max(embed_dl, whisper_dl)
    assert hf_offline > last_download, "HF_HUB_OFFLINE must be set after the model downloads"
    assert tf_offline > last_download, "TRANSFORMERS_OFFLINE must be set after the model downloads"


def test_hub_kernels_are_off_before_the_first_model_load():
    """transformers fetches compiled kernels by default; neither the build nor the service may."""
    lines = DOCKERFILE.read_text().splitlines()
    assert _line_of("    USE_HUB_KERNELS=0", lines) < _line_of("SentenceTransformer(", lines)


def test_every_model_download_is_pinned_to_a_commit():
    """A rebuild downloads the reviewed weights, never what a repository's main branch holds."""
    import re

    text = DOCKERFILE.read_text()
    downloads = [line for line in text.splitlines() if "SentenceTransformer(" in line]
    downloads += [line for line in text.splitlines() if "WhisperModel(" in line]
    assert len(downloads) == 3  # the embedder, Whisper and its fallback
    for line in downloads:
        assert "revision='${DM_AI_" in line, line
    pins = dict(re.findall(r"^ARG (DM_AI_\w*REVISION)=(\S*)$", text, re.MULTILINE))
    assert set(pins) == {
        "DM_AI_EMBED_REVISION",
        "DM_AI_WHISPER_REVISION",
        "DM_AI_WHISPER_FALLBACK_REVISION",
    }
    assert all(re.fullmatch(r"[0-9a-f]{40}", sha) for sha in pins.values()), pins
