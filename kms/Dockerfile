# DossierMD key service — holds the KMS master key, and nothing else.
#
# Pinned by digest (supply-chain), same base as the ai sidecar. Re-resolve with:
#   docker buildx imagetools inspect python:3.14-slim
FROM python:3.14-slim@sha256:9aaa474097d094040649f2162a627c0049b408f52138d980916788d80f04802f

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# `upgrade` takes Debian security fixes for packages the pinned base already carries.
RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/*

# Built from the repository root (for LICENSE and NOTICE): every path is under kms/.
COPY kms/requirements.lock.txt .
RUN pip install --require-hashes --no-deps -r requirements.lock.txt
# The runtime needs no installer; the base image's bundled pip is outside our lock.
RUN python -m pip uninstall --yes pip

# A package, so the image imports exactly the module the tests import (kms.budgets).
COPY kms/main.py kms/budgets.py ./kms/
COPY kms/xwing.py ./kms/
# The licence and its notices travel with the image (pyproject.toml's license-files).
COPY LICENSE NOTICE /usr/share/doc/dossiermd/
LABEL org.opencontainers.image.licenses="LicenseRef-PolyForm-Shield-1.0.0"

# Run unprivileged. This process's whole job is to hold one secret; it needs no root, no
# package manager at runtime, and no write access to its own code: /app stays root's.
RUN useradd --create-home --uid 10001 kms
USER kms

EXPOSE 8002

# Single worker on purpose: the in-process admission budgets (kms/budgets.py) count calls for
# THIS process, so multiple workers (or replicas) would multiply every bound. Key wrapping is microseconds — one
# worker saturates far beyond any realistic boundary-open rate.
CMD ["uvicorn", "kms.main:app", "--no-access-log", "--no-proxy-headers", "--host", "0.0.0.0", "--port", "8002", "--workers", "1"]
