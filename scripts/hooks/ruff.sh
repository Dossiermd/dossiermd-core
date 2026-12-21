#!/usr/bin/env bash
#
# Pre-commit hook step (lefthook.yml runs it when Python files are staged): ruff lint + format
# checks over the whole tree, in Docker so no local Python or ruff install is needed.
#
# Mirrors CI: `ruff check .` + `ruff format --check .`. The first run builds a tiny ruff image
# (~10s, one-time); later runs reuse it and run offline.
#
# RUFF_VERSION is read from uv.lock and stays inside pyproject's range;
# tests/test_ruff_pin_drift.py checks both so the hook and CI format identically.
set -euo pipefail

REPO_ROOT="$(git rev-parse --show-toplevel)"
RUFF_VERSION="$(awk '$0 == "name = \"ruff\"" {getline; gsub(/^version = "|"$/, ""); print}' "$REPO_ROOT/uv.lock")"
IMAGE="dossiermd-ruff:${RUFF_VERSION}"

if ! command -v docker >/dev/null 2>&1; then
  echo "pre-commit: docker not found; cannot run ruff. Install docker or run" >&2
  echo "            'ruff check . && ruff format .' manually, then commit." >&2
  exit 1
fi

# Build the pinned ruff image once.
if ! docker image inspect "$IMAGE" >/dev/null 2>&1; then
  echo "pre-commit: building $IMAGE (one-time)…" >&2
  docker build -q -t "$IMAGE" -f - "$REPO_ROOT" >/dev/null <<'DOCKERFILE'
FROM python:3.14-slim@sha256:9aaa474097d094040649f2162a627c0049b408f52138d980916788d80f04802f
COPY --from=ghcr.io/astral-sh/uv:0.12.12@sha256:73d2665b478d8fa2de1cf105c6841f8e9cb6b09e568fc7700440c09f8fcd7ac4 /uv /usr/local/bin/uv
COPY pyproject.toml uv.lock /tmp/workspace/
COPY kms/pyproject.toml /tmp/workspace/kms/
COPY ai/pyproject.toml /tmp/workspace/ai/
RUN cd /tmp/workspace \
    && uv export --quiet --frozen --extra dev --no-emit-project --no-annotate -o /tmp/dev.txt \
    && awk '/^ruff==/{printing=1} printing && /^[^ ]/ && !/^ruff==/{exit} printing{print}' /tmp/dev.txt > /tmp/ruff.txt \
    && grep -q '^ruff==' /tmp/ruff.txt \
    && UV_NO_CACHE=1 uv pip install --system --require-hashes --no-deps -r /tmp/ruff.txt
DOCKERFILE
fi

# Run as the invoking user so no root-owned files appear; cache in /tmp.
docker run --rm \
  --user "$(id -u):$(id -g)" \
  -e HOME=/tmp \
  -v "$REPO_ROOT":/w -w /w \
  "$IMAGE" sh -c '
    set -e
    ruff check --cache-dir /tmp/ruff-cache .
    ruff format --cache-dir /tmp/ruff-cache --check .
  ' || {
    echo "pre-commit: ruff failed. Fix issues (try 'ruff check --fix . && ruff format .')" >&2
    echo "            or, via Docker:" >&2
    echo "            docker run --rm -v \"\$PWD\":/w -w /w $IMAGE sh -c 'ruff check --fix . && ruff format .'" >&2
    exit 1
  }
