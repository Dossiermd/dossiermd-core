FROM python:3.14-slim@sha256:9aaa474097d094040649f2162a627c0049b408f52138d980916788d80f04802f
WORKDIR /runner
# `upgrade` takes Debian security fixes for packages the pinned base already carries.
RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/*
ENV PYTHONDONTWRITEBYTECODE=1
COPY app/backup/limits.py app/backup/inventory.py /runner/app/backup/
COPY restore_runner/__init__.py restore_runner/protocol.py restore_runner/graph.py restore_runner/worker.py restore_runner/probe.py /runner/restore_runner/
# The licence and its notices travel with the image (pyproject.toml's license-files).
COPY LICENSE NOTICE /usr/share/doc/dossiermd/
LABEL org.opencontainers.image.licenses="LicenseRef-PolyForm-Shield-1.0.0"
USER 10001:10001
ENTRYPOINT ["/usr/local/bin/python", "-I", "-c", "import sys; sys.path.insert(0, '/runner'); from restore_runner.worker import main; raise SystemExit(main())"]
