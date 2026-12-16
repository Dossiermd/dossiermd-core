"""The `ollama-pull` setup service provisions every model the ai sidecar is configured for.

`ollama` itself has no egress, so a model can only arrive through this one-shot helper. If it
pulls just the chat model, setting DM_AI_VISION_MODEL leaves the meal-photo tier pointing at a
model that was never fetched. These tests run the service's real command against a fake
`ollama` binary that records what it was asked to pull.
"""

import os
import shlex
import subprocess
from pathlib import Path

import pytest
import yaml

_REPO = Path(__file__).resolve().parents[1]
_SERVICE = yaml.safe_load((_REPO / "docker-compose.yml").read_text())["services"]["ollama-pull"]


def _pulls(tmp_path: Path, vision_model: str | None) -> list[str]:
    log = tmp_path / "pulls.log"
    fake = tmp_path / "ollama"
    fake.write_text(f'#!/bin/sh\n[ "$1" = pull ] && echo "$2" >> {shlex.quote(str(log))}\nexit 0\n')
    fake.chmod(0o755)
    # Compose escapes a literal `$` as `$$`; undo that to get the script the container runs.
    (script,) = shlex.split(_SERVICE["command"])
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"}
    env["DM_AI_CHAT_MODEL"] = _SERVICE["environment"]["DM_AI_CHAT_MODEL"]
    env.pop("DM_AI_VISION_MODEL", None)
    if vision_model is not None:
        env["DM_AI_VISION_MODEL"] = vision_model
    subprocess.run(  # noqa: S603 — trusted repo config, `ollama` replaced with a test fake
        [*_SERVICE["entrypoint"], script.replace("$$", "$")], env=env, check=True, timeout=30
    )
    return log.read_text().split() if log.exists() else []


def test_the_vision_model_is_forwarded_from_the_environment():
    assert _SERVICE["environment"]["DM_AI_VISION_MODEL"] == "${DM_AI_VISION_MODEL:-}"


@pytest.mark.parametrize("vision_model", [None, ""])
def test_without_a_vision_model_only_the_chat_model_is_pulled(tmp_path, vision_model):
    assert _pulls(tmp_path, vision_model) == ["llama3.2:3b"]


def test_a_configured_vision_model_is_pulled_too(tmp_path):
    assert _pulls(tmp_path, "qwen2.5vl:3b") == ["llama3.2:3b", "qwen2.5vl:3b"]
