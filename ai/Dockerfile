# DossierMD AI microservice (embeddings + grounded chat). CPU-only by default.
#
# Build this image locally; do not distribute it prebuilt. The PyAV (av) wheels that
# faster-whisper pulls in bundle FFmpeg built with GPL components (x264, x265), and the GPL's
# terms conflict with the PolyForm Shield License that covers this service (see NOTICE).
# Pinned by digest (supply-chain). Re-resolve: docker buildx imagetools inspect python:3.14-slim
FROM python:3.15-slim@sha256:0f67aa500f18586fe4e9bb124c4431661e28e5254fddab76027fc8b8fc751b8a

# USE_HUB_KERNELS=0: transformers otherwise looks for compute kernels (compiled code) to fetch
# from the Hugging Face hub whenever it loads a model.
ENV PYTHONUNBUFFERED=1 \
    HF_HOME=/models \
    SENTENCE_TRANSFORMERS_HOME=/models \
    USE_HUB_KERNELS=0 \
    PATH="/opt/venv/bin:$PATH"

WORKDIR /app

# `upgrade` takes Debian security fixes for packages the pinned base already carries.
RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/*

# The lock takes torch from its CPU-only index (including cp314 wheels) and the rest from
# PyPI, each artifact by its recorded hash; nothing is resolved here, so nothing can replace
# torch with CUDA. The installer is mounted for this step only: it is not in the image.
RUN --mount=from=ghcr.io/astral-sh/uv:0.12.12@sha256:73d2665b478d8fa2de1cf105c6841f8e9cb6b09e568fc7700440c09f8fcd7ac4,source=/uv,target=/usr/local/bin/uv \
    --mount=type=bind,source=pyproject.toml,target=/workspace/pyproject.toml \
    --mount=type=bind,source=uv.lock,target=/workspace/uv.lock \
    --mount=type=bind,source=kms/pyproject.toml,target=/workspace/kms/pyproject.toml \
    --mount=type=bind,source=ai/pyproject.toml,target=/workspace/ai/pyproject.toml \
    cd /workspace \
    && UV_PROJECT_ENVIRONMENT=/opt/venv UV_NO_CACHE=1 UV_PYTHON_DOWNLOADS=never \
        uv sync --frozen --package dossiermd-ai --no-dev --no-build --compile-bytecode
# Nothing installs at runtime; remove the base interpreter's bundled, unpinned pip.
RUN /usr/local/bin/python -m pip uninstall --yes pip

# Pre-download the default embedding model at build time so the first request is fast and the
# running container needs no network (privacy posture: no model fetches at request time).
# Every Hugging Face download is pinned to a 40-character commit, so a rebuild fetches exactly
# the reviewed files and never whatever a repository's main branch holds that day. The ENV copies
# let ai/main.py load the same commit from the offline cache. A different model needs its own
# commit: read it from https://huggingface.co/api/models/<repo>, field "sha".
ARG DM_AI_EMBED_MODEL=sentence-transformers/all-MiniLM-L6-v2
ARG DM_AI_EMBED_REVISION=1110a243fdf4706b3f48f1d95db1a4f5529b4d41
ENV DM_AI_EMBED_REVISION=${DM_AI_EMBED_REVISION}
RUN python -c "from sentence_transformers import SentenceTransformer; SentenceTransformer('${DM_AI_EMBED_MODEL}', revision='${DM_AI_EMBED_REVISION}')"

# Pre-download the Whisper models (same no-network-at-request-time posture).
#
# BOTH are baked, deliberately. The offline switch below means a model that is not in this layer
# can never be fetched at runtime. The image default is large-v3-turbo. Keep small baked for
# RAM-constrained hosts:
# turbo peaks at 2079 MB resident with MiniLM alongside it. An unbaked model cannot run offline.
# large-v3-turbo is the dropbox-dash/faster-whisper-large-v3-turbo repository (faster-whisper
# still names its former owner, mobiuslabsgmbh; Hugging Face redirects), small is
# Systran/faster-whisper-small.
ARG DM_AI_WHISPER_MODEL=large-v3-turbo
ARG DM_AI_WHISPER_REVISION=0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf
ARG DM_AI_WHISPER_MODEL_FALLBACK=small
ARG DM_AI_WHISPER_FALLBACK_REVISION=536b0662742c02347bc0e980a01041f333bce120
ENV DM_AI_WHISPER_REVISION=${DM_AI_WHISPER_REVISION} \
    DM_AI_WHISPER_MODEL_FALLBACK=${DM_AI_WHISPER_MODEL_FALLBACK} \
    DM_AI_WHISPER_FALLBACK_REVISION=${DM_AI_WHISPER_FALLBACK_REVISION}
RUN python -c "from faster_whisper import WhisperModel; WhisperModel('${DM_AI_WHISPER_MODEL}', device='cpu', compute_type='int8', revision='${DM_AI_WHISPER_REVISION}')" \
    && python -c "from faster_whisper import WhisperModel; WhisperModel('${DM_AI_WHISPER_MODEL_FALLBACK}', device='cpu', compute_type='int8', revision='${DM_AI_WHISPER_FALLBACK_REVISION}')"

# Enforce the no-network-at-request-time posture. MUST come AFTER the build-time downloads above
# (they need the network): from here on huggingface_hub/transformers load only from the /models
# cache and never issue a HEAD to huggingface.co. Without this, the first /embed in a no-egress
# deploy stalls on the ~10s HF revision-check timeout and fails the reindex job.
ENV HF_HUB_OFFLINE=1 \
    TRANSFORMERS_OFFLINE=1

COPY ai/main.py ai/record_explanations.py ./ai/
COPY app/services/record_explanations/transport.py ./app/services/record_explanations/
# The licence and its notices travel with the image (pyproject.toml's license-files).
COPY LICENSE NOTICE /usr/share/doc/dossiermd/
LABEL org.opencontainers.image.licenses="LicenseRef-PolyForm-Shield-1.0.0"

# Run as non-root (mirrors the main API Dockerfile). /models holds the pre-downloaded
# embedding model and must stay writable for HF cache/lock files at runtime.
RUN useradd --create-home --uid 10001 appuser \
    && chown -R appuser /models
USER appuser

EXPOSE 8001
CMD ["uvicorn", "ai.main:app", "--no-access-log", "--no-proxy-headers", "--host", "0.0.0.0", "--port", "8001"]
