FROM python:3.14-slim@sha256:9aaa474097d094040649f2162a627c0049b408f52138d980916788d80f04802f AS dependencies
# The installer, pinned by digest, only in the build stages (the API Dockerfile's copy).
COPY --from=ghcr.io/astral-sh/uv:0.12.12@sha256:73d2665b478d8fa2de1cf105c6841f8e9cb6b09e568fc7700440c09f8fcd7ac4 /uv /usr/local/bin/uv
ENV UV_NO_CACHE=1 \
    UV_PYTHON_DOWNLOADS=never
WORKDIR /build
COPY pyproject.toml uv.lock ./
COPY kms/pyproject.toml ./kms/
COPY ai/pyproject.toml ./ai/
# Build backends (the lock's build group) stay in this stage; the venv sees them through its
# system site-packages to build dkimpy without build isolation.
RUN uv export --quiet --frozen --only-group build --no-emit-project -o /tmp/build.txt \
    && uv pip install --system --require-hashes --no-deps -r /tmp/build.txt \
    && uv venv --system-site-packages /opt/venv
# RapidOCR declares headless OpenCV; the lock overrides GUI OpenCV away.
# [s3] includes boto3 for the production blob store (app/services/blobstore.py).
RUN uv export --quiet --frozen --extra s3 --no-emit-project -o /tmp/runtime.txt \
    && uv pip install --python /opt/venv --require-hashes --no-deps --no-build-isolation --reinstall --compile-bytecode -r /tmp/runtime.txt

FROM python:3.14-slim@sha256:9aaa474097d094040649f2162a627c0049b408f52138d980916788d80f04802f AS runtime
RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && apt-get install -y --no-install-recommends tesseract-ocr poppler-utils \
    && rm -rf /var/lib/apt/lists/*
# Nothing installs at runtime; remove the base interpreter's bundled, unpinned pip.
RUN /usr/local/bin/python -m pip uninstall --yes pip
COPY --from=dependencies /opt/venv /opt/venv
ENV PATH=/opt/venv/bin:/usr/local/bin:/usr/bin:/bin LANG=C.UTF-8 \
    OMP_NUM_THREADS=1 ORT_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /srv
RUN mkdir -p app/services app/export parser_runner && touch app/__init__.py app/services/__init__.py app/export/__init__.py parser_runner/__init__.py
COPY parser_runner/contract.py parser_runner/algorithms.py parser_runner/clinical_types.py parser_runner/file_previews.py parser_runner/heif.py parser_runner/
COPY app/export/dicom_preview_worker.py app/export/
COPY app/services/image_worker.py app/services/
COPY app/services/voice_intent.py app/services/voice_time.py app/services/supplement_classify.py app/services/
COPY app/services/health_import.py app/services/import_issues.py app/services/route_import.py app/services/parser_limits.py app/services/
COPY app/services/extract.py app/services/lab_catalog.py app/services/lab_units.py app/services/sandbox_worker.py app/services/zip_decode.py app/services/decrypt.py app/services/
# The licence and its notices travel with the image (pyproject.toml's license-files).
COPY LICENSE NOTICE /usr/share/doc/dossiermd/
LABEL org.opencontainers.image.licenses="LicenseRef-PolyForm-Shield-1.0.0"
USER 10001:10001
ENTRYPOINT ["/opt/venv/bin/python", "-m", "app.services.sandbox_worker"]

# The broker and its jobs in one locked-down container, for a single-machine install (ADR-0068):
# compose.selfhost.yml runs it. Each job is a fresh child process of the broker, with the job
# image's own code, limits and empty environment; there is no container engine.
FROM runtime AS sidecar
COPY parser_runner/main.py parser_runner/process_runtime.py parser_runner/observer.py parser_runner/scheduler.py parser_runner/
COPY app/route_freeze.py app/
ENV DM_PARSER_RUNTIME=process
EXPOSE 8004
ENTRYPOINT ["/opt/venv/bin/uvicorn", "--factory", "parser_runner.main:create_app", "--host", "0.0.0.0", "--port", "8004", "--no-access-log", "--no-server-header"]

FROM runtime AS probe
COPY tests/parser_probe_worker.py /srv/parser_probe_worker.py
ENTRYPOINT ["/opt/venv/bin/python", "-m", "parser_probe_worker"]

# The broker (parser_runner.main) for a dedicated parser host. Never run as a container: the
# host copies this interpreter (/usr/local) and /opt/dossiermd-parser out of the image by digest
# and runs it as a service. Only the broker's import closure and its hash-locked packages.
FROM python:3.14-slim@sha256:9aaa474097d094040649f2162a627c0049b408f52138d980916788d80f04802f AS broker-dependencies
COPY --from=ghcr.io/astral-sh/uv:0.12.12@sha256:73d2665b478d8fa2de1cf105c6841f8e9cb6b09e568fc7700440c09f8fcd7ac4 /uv /usr/local/bin/uv
ENV UV_NO_CACHE=1 \
    UV_PYTHON_DOWNLOADS=never
WORKDIR /build
COPY pyproject.toml uv.lock ./
COPY kms/pyproject.toml ./kms/
COPY ai/pyproject.toml ./ai/
RUN uv export --quiet --frozen --no-emit-project --no-annotate -o /tmp/runtime.txt \
    && awk -v names="annotated-doc annotated-types anyio click dnspython email-validator fastapi h11 idna opentelemetry-api pydantic pydantic-core python-multipart starlette typing-extensions typing-inspection uvicorn" \
      'BEGIN { n = split(names, list, " "); for (i = 1; i <= n; i++) want[list[i]] = 1 } /^[^ #]/ { split($1, pin, "=="); keep = (pin[1] in want) } keep { print }' \
      /tmp/runtime.txt > /tmp/broker.txt \
    && test "$(grep -c '^[a-z]' /tmp/broker.txt)" = 17 \
    && uv venv /opt/dossiermd-parser/venv \
    && uv pip install --python /opt/dossiermd-parser/venv --require-hashes --no-deps -r /tmp/broker.txt

FROM python:3.14-slim@sha256:9aaa474097d094040649f2162a627c0049b408f52138d980916788d80f04802f AS broker
RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/* \
    && /usr/local/bin/python -m pip uninstall --yes pip
COPY --from=broker-dependencies /opt/dossiermd-parser/venv /opt/dossiermd-parser/venv
WORKDIR /opt/dossiermd-parser
RUN mkdir -p app parser_runner && touch app/__init__.py parser_runner/__init__.py
COPY parser_runner/main.py parser_runner/contract.py parser_runner/observer.py parser_runner/runtime.py parser_runner/scheduler.py parser_runner/
COPY app/route_freeze.py app/
# The licence and its notices travel with the image (pyproject.toml's license-files).
COPY LICENSE NOTICE /usr/share/doc/dossiermd/
LABEL org.opencontainers.image.licenses="LicenseRef-PolyForm-Shield-1.0.0"
USER 65534:65534
ENV PYTHONDONTWRITEBYTECODE=1
CMD ["/opt/dossiermd-parser/venv/bin/python", "-c", "import parser_runner.main, uvicorn"]
