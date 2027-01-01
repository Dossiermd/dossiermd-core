# Extension packages (app/extensions.py), empty by default: the image runs the core. A build
# that adds one passes its directory as this named context, which replaces the stage, e.g.
# `--build-context extensions=<dir holding the package>`.
FROM scratch AS extensions

# Pinned by digest (supply-chain). Re-resolve: docker buildx imagetools inspect python:3.14-slim
FROM python:3.14-slim@sha256:9aaa474097d094040649f2162a627c0049b408f52138d980916788d80f04802f AS dependencies

# The installer, pinned by digest (supply-chain), only in this build stage. Its version is
# pyproject.toml's required-version. Re-resolve: docker buildx imagetools inspect ghcr.io/astral-sh/uv:<version>
COPY --from=ghcr.io/astral-sh/uv:0.12.12@sha256:73d2665b478d8fa2de1cf105c6841f8e9cb6b09e568fc7700440c09f8fcd7ac4 /uv /usr/local/bin/uv
ENV UV_NO_CACHE=1 \
    UV_PYTHON_DOWNLOADS=never

WORKDIR /srv
# The workspace and its one lock. uv.lock holds a hash for every artifact; each install
# below takes the exact, hash-checked set it exports and resolves nothing.
COPY pyproject.toml uv.lock ./
COPY kms/pyproject.toml ./kms/
COPY ai/pyproject.toml ./ai/
# Build backends (the lock's build group) stay in this stage. The venv sees them through
# its system site-packages to build dkimpy and this project without build isolation, while
# --reinstall ensures every runtime dependency is copied into the venv itself.
RUN uv export --quiet --frozen --only-group build --no-emit-project -o /tmp/build.txt \
    && uv pip install --system --require-hashes --no-deps -r /tmp/build.txt \
    && uv venv --system-site-packages /opt/venv
# RapidOCR declares headless OpenCV; the lock overrides GUI OpenCV away.
# [s3] includes boto3 for the production blob store (app/services/blobstore.py).
RUN uv export --quiet --frozen --extra s3 --no-emit-project -o /tmp/runtime.txt \
    && uv pip install --python /opt/venv --require-hashes --no-deps --no-build-isolation --reinstall --compile-bytecode -r /tmp/runtime.txt
# An extension's own hash locks (requirements*.txt at the root of the extensions context, e.g.
# a billing library), on top of the core lock. None in a core build.
COPY --from=extensions / /tmp/extensions/
RUN for lock in /tmp/extensions/requirements*.txt; do \
        [ -f "$lock" ] || continue; \
        uv pip install --python /opt/venv --require-hashes --no-deps --reinstall --compile-bytecode -r "$lock"; \
    done
# pyproject.toml names LICENSE and NOTICE as license-files: the install reads them.
COPY LICENSE NOTICE ./
# Install metadata before the source exists, leaving only /srv/app importable.
RUN uv pip install --python /opt/venv --no-deps --no-build-isolation .

# PostgreSQL 16 client tools for the worker's nightly regional backup (app/backup/regional.py):
# pg_dump must be the managed server's major version (a newer one writes archives a PG16
# pg_restore cannot read). Taken from the SAME pinned image compose and CI run, with every
# library they link except glibc's into a private /opt/pg16/lib: only the pg_dump child gets
# LD_LIBRARY_PATH, so nothing else in the image loads them. (The PGDG apt repo was the
# alternative; it drops a pinned patch version from its index at the next release.)
FROM postgres:19-bookworm@sha256:4883da92f5782327992f60b6ce96c4f20040c73bad8486cf8c40f9ed4c0b578b AS pg16-client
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

# The api image (also the worker's and the migrations'): the default target, through the
# `FROM api` that ends this file. The file also builds the edge (target `edge`) and the
# quick-start server (target `server`).
FROM python:3.14-slim@sha256:9aaa474097d094040649f2162a627c0049b408f52138d980916788d80f04802f AS api

# SQLite would put an archive's staged readings in /var/tmp; /tmp is the scratch volume.
ENV PYTHONUNBUFFERED=1 \
    SQLITE_TMPDIR=/tmp \
    PATH="/opt/venv/bin:$PATH"

WORKDIR /srv

# Nothing installs at runtime; remove the base interpreter's bundled, unpinned pip.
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
    && chown appuser:appuser /var/lib/dossiermd/erasure-ledger \
    && install -d -o appuser -g appuser -m 0700 /var/lib/dossiermd/restore /run/dossiermd-restore-runner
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
# The commit this image is built from: in the start-up log line, /readyz and the operator
# console's bug reports. Empty reads as `unknown`.
ARG DOSSIERMD_BUILD=""
ENV DOSSIERMD_BUILD=${DOSSIERMD_BUILD}
CMD ["sh", "-c", "exec uvicorn app.main:app --no-access-log --no-server-header --no-proxy-headers --host 0.0.0.0 --port 8000 --workers ${DM_API_WORKERS:-2}"]

# --- The edge (target `edge`): Caddy serving the built web app and operator console, with the
# browser security headers each build writes, in front of the API. compose.selfhost.yml runs it
# on 80/443 with automatic HTTPS; docker-compose.yml runs it on 7401/7402 over plain HTTP for
# development.

# Pinned by digest (supply-chain): Node 24, the version CI builds the apps with.
FROM node:24-alpine@sha256:deb5d6677935319519001805859a80efb24b45a7e9e291f574809f3b938eba6f AS apps
WORKDIR /repo
# npm ci installs exactly each lock file, and --ignore-scripts runs no package's install script.
COPY shared/package.json shared/package-lock.json shared/
COPY web/package.json web/package-lock.json web/
COPY admin/package.json admin/package-lock.json admin/
RUN npm --prefix shared ci --ignore-scripts --no-audit --no-fund \
    && npm --prefix web ci --ignore-scripts --no-audit --no-fund \
    && npm --prefix admin ci --ignore-scripts --no-audit --no-fund
COPY package.json LICENSE NOTICE ./
COPY deploy/edge/browser-policy.mjs deploy/edge/
# The apps' type-check also reads these shared fixtures and data tables.
COPY tests/fixtures tests/fixtures
COPY app/data app/data
COPY shared shared
COPY web web
COPY admin admin
# Each app calls the API on its own origin, under /api.
ENV VITE_API_URL=/api
RUN npm run build:web && npm run build:admin

FROM caddy:2@sha256:4851e54a46b206517c574821bb5cc67f170d2156041e9fbc4c9193b45e84a75b AS edge
COPY --from=apps /repo/web/dist /srv/web
COPY --from=apps /repo/web/dist-policy /etc/caddy/policy/patient
COPY --from=apps /repo/admin/dist /srv/admin
COPY --from=apps /repo/admin/dist-policy /etc/caddy/policy/admin
COPY deploy/edge/Caddyfile /etc/caddy/Caddyfile
# The licence and its notices travel with the image.
COPY LICENSE NOTICE /usr/share/doc/dossiermd/
LABEL org.opencontainers.image.licenses="LicenseRef-PolyForm-Shield-1.0.0"
# The two site addresses. A bare host name gets a certificate; ":7401" serves plain HTTP.
ENV DM_APP_ADDRESS=app.example.com \
    DM_ADMIN_ADDRESS=admin.example.com:7402

# --- The quick-start server (target `server`, compose.quickstart.yml, ADR-0071) --------------
# The api image plus the key service and the edge, run as separate users by
# deploy/server/supervisor.py.

# The key service's own dependencies, exactly as kms/Dockerfile installs them.
FROM dependencies AS kms-dependencies
RUN UV_PROJECT_ENVIRONMENT=/opt/kms-venv \
    uv sync --frozen --package dossiermd-kms --no-dev --no-build --compile-bytecode

FROM api AS server
USER root
COPY --from=kms-dependencies /opt/kms-venv /opt/kms-venv
COPY kms/main.py kms/budgets.py kms/xwing.py /opt/kms/kms/
COPY --from=edge /usr/bin/caddy /usr/bin/caddy
COPY --from=edge /srv/web /srv/web
COPY --from=edge /srv/admin /srv/admin
COPY --from=edge /etc/caddy /etc/caddy
COPY --chmod=755 deploy/server/supervisor.py /usr/local/bin/dossiermd-server
# The key service and the edge each run as their own user. Caddy's certificates live in /data
# and /config, owned by it, so a fresh volume takes that owner.
# The API and the worker share appuser (the files they write are 0600), so each runs a copy of the
# interpreter that appuser may execute but not read: the kernel then marks the process
# non-dumpable, and one cannot read the other's environment (its key-service token) or memory.
RUN useradd --create-home --uid 10002 kms \
    && useradd --create-home --uid 10003 edge \
    && mkdir -p /data /config \
    && chown edge:edge /data /config \
    && install -m 0111 /usr/local/bin/python3.14 /opt/venv/bin/python-sealed
EXPOSE 80 443 7402
# Starts as root only to run each process as its own user (compose.quickstart.yml allows no
# other privilege).
CMD ["/usr/local/bin/python", "/usr/local/bin/dossiermd-server"]

# The default target: the api image.
FROM api
