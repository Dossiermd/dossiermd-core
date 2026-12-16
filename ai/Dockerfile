# DossierMD AI microservice (embeddings + grounded chat). CPU-only by default.
#
# Build this image locally; do not distribute it prebuilt. The PyAV (av) wheels that
# faster-whisper pulls in bundle FFmpeg built with GPL components (x264, x265), and the GPL's
# terms conflict with the PolyForm Shield License that covers this service (see NOTICE).
# Pinned by digest (supply-chain). Re-resolve: docker buildx imagetools inspect python:3.14-slim
FROM python:3.14-slim@sha256:9aaa474097d094040649f2162a627c0049b408f52138d980916788d80f04802f

ENV PYTHONUNBUFFERED=1 \
    HF_HOME=/models \
    SENTENCE_TRANSFORMERS_HOME=/models \
    # Keep torch CPU-only + lean.
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# `upgrade` takes Debian security fixes for packages the pinned base already carries.
RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/*

# The hash lock resolves torch from its CPU-only index (including cp314 wheels),
# with the rest from PyPI. Exact pins and --require-hashes reject substituted
# artifacts from either index; no second resolver can replace torch with CUDA.
COPY ai/requirements.lock.txt .
RUN pip install --require-hashes --no-deps \
    --extra-index-url https://download.pytorch.org/whl/cpu -r requirements.lock.txt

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
