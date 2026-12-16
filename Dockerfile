# Extension packages (app/extensions.py), empty by default: the image runs the core. A build
# that adds one passes its directory as this named context, which replaces the stage, e.g.
# `--build-context extensions=<dir holding the package>`.
FROM scratch AS extensions

# Pinned by digest (supply-chain). Re-resolve: docker buildx imagetools inspect python:3.14-slim
FROM python:3.14-slim@sha256:9aaa474097d094040649f2162a627c0049b408f52138d980916788d80f04802f AS dependencies

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /srv
COPY requirements-build.txt requirements.txt ./
# Build backends stay in this stage. The venv can use them to build dkimpy, while
# --ignore-installed ensures every runtime dependency is copied into the venv.
RUN pip install --require-hashes --no-deps -r requirements-build.txt \
    && python -m venv --system-site-packages --without-pip /opt/venv
# Copy only the audited installer into the venv; build backends stay in this stage.
RUN awk '/^pip==/{printing=1} printing && /^[^ ]/ && !/^pip==/{exit} printing{print}' requirements-build.txt > /tmp/pip.txt \
    && grep -q '^pip==' /tmp/pip.txt \
    && python -m pip --python /opt/venv install --require-hashes --no-deps --ignore-installed -r /tmp/pip.txt \
    && /opt/venv/bin/python -m pip --version | grep -q ' from /opt/venv/'
# RapidOCR declares headless OpenCV; the lock and --no-deps guard against GUI OpenCV.
# [s3] includes boto3 for the production blob store (app/services/blobstore.py).
RUN python -m pip --python /opt/venv install --require-hashes --no-deps --no-build-isolation --ignore-installed -r requirements.txt
# An extension's own hash locks (requirements*.txt at the root of the extensions context, e.g.
# a billing library), on top of the core lock. None in a core build.
COPY --from=extensions / /tmp/extensions/
RUN for lock in /tmp/extensions/requirements*.txt; do \
        [ -f "$lock" ] || continue; \
        python -m pip --python /opt/venv install --require-hashes --no-deps --ignore-installed -r "$lock"; \
    done
# pyproject.toml names LICENSE and NOTICE as license-files: the install reads them.
COPY pyproject.toml LICENSE NOTICE ./
# Install metadata before the source exists, leaving only /srv/app importable.
RUN python -m pip --python /opt/venv install --no-deps --no-build-isolation .

# PostgreSQL 16 client tools for the worker's nightly regional backup (app/backup/regional.py):
# pg_dump must be the managed server's major version (a newer one writes archives a PG16
# pg_restore cannot read). Taken from the SAME pinned image compose and CI run, with every
# library they link except glibc's into a private /opt/pg16/lib: only the pg_dump child gets
# LD_LIBRARY_PATH, so nothing else in the image loads them. (The PGDG apt repo was the
# alternative; it drops a pinned patch version from its index at the next release.)
FROM pgvector/pgvector:pg16@sha256:484e838076e04939d27d3e176e91c86eea96236126023be8d3059761122e579f AS pg16-client
# The Debian copyright file of every package those files come from goes to /opt/pg16/copyright,
# so the image carries their licences (PostgreSQL, and LGPL/GPL libraries such as GnuTLS).
RUN mkdir -p /opt/pg16/bin /opt/pg16/lib /opt/pg16/copyright \
    && cp /usr/lib/postgresql/16/bin/pg_dump /usr/lib/postgresql/16/bin/pg_restore /opt/pg16/bin/ \
    && ldd /opt/pg16/bin/pg_dump /opt/pg16/bin/pg_restore \
        | awk '$2 == "=>" && $3 ~ /^\// {print $3}' | sort -u \
        | grep -Ev '/(libc|libm|libresolv|libpthread|libdl|librt)\.so' > /tmp/pg16-libs \
    && xargs -r cp -L -t /opt/pg16/lib/ < /tmp/pg16-libs \
    && for f in /usr/lib/postgresql/16/bin/pg_dump $(cat /tmp/pg16-libs); do \
        real=$(readlink -f "$f"); \
        pkg=$( (dpkg -S "$real" || dpkg -S "${real#/usr}") 2>/dev/null | head -n1 | cut -d: -f1); \
        cp "/usr/share/doc/$pkg/copyright" "/opt/pg16/copyright/$pkg" || exit 1; \
    done

FROM python:3.14-slim@sha256:9aaa474097d094040649f2162a627c0049b408f52138d980916788d80f04802f

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PATH="/opt/venv/bin:$PATH"

WORKDIR /srv

# The venv supplies the audited pip; remove the base interpreter's bundled copy.
RUN /usr/local/bin/python -m pip uninstall --yes pip

# tesseract + poppler power the optional OCR fallback (image-only PDFs / image uploads).
# `upgrade` takes Debian security fixes for packages the pinned base already carries.
RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && apt-get install -y --no-install-recommends tesseract-ocr poppler-utils \
    && rm -rf /var/lib/apt/lists/*

COPY --from=dependencies /opt/venv /opt/venv
COPY --from=pg16-client /opt/pg16 /opt/pg16
# Build-time proof the backup client is PostgreSQL 16 and resolves every library it needs.
RUN LD_LIBRARY_PATH=/opt/pg16/lib /opt/pg16/bin/pg_dump --version | grep -q '^pg_dump (PostgreSQL) 16\.' \
    && LD_LIBRARY_PATH=/opt/pg16/lib /opt/pg16/bin/pg_restore --version | grep -q '^pg_restore (PostgreSQL) 16\.' \
    && ! LD_LIBRARY_PATH=/opt/pg16/lib ldd /opt/pg16/bin/pg_dump /opt/pg16/bin/pg_restore | grep -q 'not found'
COPY app ./app
# app/ imports these top-level packages beside itself: parser_runner at startup (app.main,
# app.models.measurement), restore_runner when the backup restore runner loads
# (app/backup/runner.py, imported lazily from the CLI and the archive path). Without them uvicorn
# dies at import time, or a restore fails when it first runs.
COPY parser_runner ./parser_runner
COPY restore_runner ./restore_runner
# Imported only when DM_EXTENSIONS names it. Copies nothing unless the build supplies one.
COPY --from=extensions / ./
RUN python -c 'from app.security.password_policy import common_password_hashes; assert len(common_password_hashes()) == 97746'
COPY alembic.ini ./
COPY migrations ./migrations
# The licence and its notices travel with the image (pyproject.toml's license-files).
COPY LICENSE NOTICE /usr/share/doc/dossiermd/
LABEL org.opencontainers.image.licenses="LicenseRef-PolyForm-Shield-1.0.0"

# Run as non-root.
RUN useradd --create-home --uid 10001 appuser \
    && mkdir -p /var/lib/dossiermd/erasure-ledger \
    && chown appuser:appuser /var/lib/dossiermd/erasure-ledger
USER appuser

EXPOSE 8000
# This API/worker image enforces operator UV sessions and fresh step-up receipts.
# Rollback inspects this marker on the immutable target digest before any apply; it grants
# no runtime authority.
LABEL org.dossiermd.operator-security="1"
# Uvicorn worker processes per container (scale with CPU cores; each worker gets its
# own DB pool — size DM_DB_POOL_SIZE so workers × (pool + overflow) stays under
# Postgres max_connections). Startup migrations are advisory-locked (app/main.py),
# so concurrent workers are safe.
ENV DM_API_WORKERS=2
CMD ["sh", "-c", "exec uvicorn app.main:app --no-access-log --no-server-header --no-proxy-headers --host 0.0.0.0 --port 8000 --workers ${DM_API_WORKERS:-2}"]
