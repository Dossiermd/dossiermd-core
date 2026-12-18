# DossierMD isolated 72-hour recovery escrow service.
FROM python:3.14-slim@sha256:9aaa474097d094040649f2162a627c0049b408f52138d980916788d80f04802f

ENV PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH"

WORKDIR /app

# `upgrade` takes Debian security fixes for packages the pinned base already carries.
RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/*

# The key service's dependency set (kms/pyproject.toml), exactly as uv.lock pins and hashes
# it, into /opt/venv. The installer is mounted for this step only: it is not in the image.
RUN --mount=from=ghcr.io/astral-sh/uv:0.12.12@sha256:73d2665b478d8fa2de1cf105c6841f8e9cb6b09e568fc7700440c09f8fcd7ac4,source=/uv,target=/usr/local/bin/uv \
    --mount=type=bind,source=pyproject.toml,target=/workspace/pyproject.toml \
    --mount=type=bind,source=uv.lock,target=/workspace/uv.lock \
    --mount=type=bind,source=kms/pyproject.toml,target=/workspace/kms/pyproject.toml \
    --mount=type=bind,source=ai/pyproject.toml,target=/workspace/ai/pyproject.toml \
    cd /workspace \
    && UV_PROJECT_ENVIRONMENT=/opt/venv UV_NO_CACHE=1 UV_PYTHON_DOWNLOADS=never \
        uv sync --frozen --package dossiermd-kms --no-dev --no-build --compile-bytecode
RUN /usr/local/bin/python -m pip uninstall --yes pip

COPY recovery_hsm/__init__.py recovery_hsm/main.py ./recovery_hsm/
COPY app/security/xwing.py ./recovery_hsm/xwing.py
# The licence and its notices travel with the image (pyproject.toml's license-files).
COPY LICENSE NOTICE /usr/share/doc/dossiermd/
LABEL org.opencontainers.image.licenses="LicenseRef-PolyForm-Shield-1.0.0"

RUN mkdir -p /data /var/lib/recovery-hsm && \
    useradd --create-home --uid 10002 recoveryhsm && \
    chown -R recoveryhsm:recoveryhsm /data /var/lib/recovery-hsm
USER recoveryhsm

EXPOSE 8003

CMD ["uvicorn", "recovery_hsm.main:app", "--no-access-log", "--no-proxy-headers", "--host", "0.0.0.0", "--port", "8003", "--workers", "1"]
