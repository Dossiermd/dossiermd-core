# DossierMD isolated 72-hour recovery escrow service.
FROM python:3.14-slim@sha256:9aaa474097d094040649f2162a627c0049b408f52138d980916788d80f04802f

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# `upgrade` takes Debian security fixes for packages the pinned base already carries.
RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/*

COPY kms/requirements.lock.txt .
RUN pip install --require-hashes --no-deps -r requirements.lock.txt && \
    python -m pip uninstall --yes pip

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
