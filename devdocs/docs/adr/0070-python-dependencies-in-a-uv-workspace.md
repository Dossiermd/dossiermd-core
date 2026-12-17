---
title: "ADR-0070: Python dependencies are one uv workspace with one hash lock"
sidebar_label: "0070: Python dependencies in a uv workspace"
sidebar_position: 70
sidebar_custom_props:
  area: "Operations and hardening"
description: "The backend and its sidecars declare their dependencies in their own pyproject.toml files, and one uv.lock pins and hashes all of them; images and CI install from that lock."
---

# ADR-0070: Python dependencies are one uv workspace with one hash lock

- **Status:** Accepted
- **Date:** 2026-12-17
- **Deciders:** Project owner

## Context

[ADR-0019](/adr/0019-hash-locked-dependencies-and-pinned-actions) pins every Python package by
exact version and artefact hash. Until now that meant one generated `requirements*.txt` lock per
install set: the API runtime, the development tools, the build backends, the CI tools (audit,
catalog, SAST, the lock generator itself) and one lock per sidecar (`kms/`, `ai/`), eleven files
in all, each with its own `.in` input. A dated release cutoff lived in a separate
`python-lock.toml`, and `scripts/lock_python.py` ran the resolver once per file.

The sets overlap heavily, and nothing but tests kept a package at the same version across
them. Each file had to be named in the Dockerfiles, the workflows, the scope checks and the
audit job, and a dependency bump touched several locks at once.

## Options considered

### Keep the per-file requirements locks

Works and is understood. It keeps the drift between sets and the bookkeeping above, and
Dependabot's security updates edit one file at a time, which the generator then has to repair.

### A uv workspace with one lock

Each service declares its dependencies in its own `pyproject.toml`; uv resolves all of them
together into one `uv.lock`, which records the hash of every artefact. One version of each
package for the whole repository, one file to review, and installs that read the lock and
resolve nothing. The cutoff moves into the projects' own `[tool.uv]` settings.

### Another lock tool (pip-tools, Poetry, PDM)

pip-tools is the per-file model again. Poetry and PDM lock one project well but have no
workspace that keeps the sidecars' sets separate within one lock.

## Decision

We will declare the Python dependencies as a uv workspace with one lock.

- The root `pyproject.toml` is the API: its dependencies, the `dev` and `s3` extras, and
  dependency groups for the build backends (`build`), the auditor (`audit`) and the catalog
  release check (`catalog`). `kms/pyproject.toml` and `ai/pyproject.toml` are virtual members
  (`package = false`) holding their sidecar's exact pins. `uv.lock` pins and hashes all of
  them. torch comes from the PyTorch CPU index, named only for torch.
- The SAST scanner is a separate project with its own lock in `scripts/sast/`. It pins several
  common libraries exactly, and in the shared lock it would hold the services to those pins.
- `[tool.uv] required-version` pins uv itself, and every image takes the uv binary from an
  image pinned by digest. uv refuses to run at another version.
- Images and CI install only from the lock: `uv sync --locked` (or `--frozen` inside an image
  build, with `--no-build`), or `uv export` followed by
  `uv pip install --require-hashes --no-deps`. No install resolves.
- The release cutoff is `[tool.uv] exclude-newer`, a fixed date, with dated per-package
  exceptions in `[tool.uv.exclude-newer-package]`. `scripts/lock_python.py` still regenerates
  and checks the locks: it keeps pins unless run with `--upgrade`, which moves the cutoff to
  seven days before the current time and drops the exceptions it has passed. `--check` is
  CI's read-only freshness test.

The rest of ADR-0019 stands: the decision to pin by hash, and how actions, images and npm
packages are pinned.

## Consequences

- One version of each package across the API, the sidecars and the CI tools, and one lock
  diff per dependency change.
- Contributors need uv at the pinned version. A plain `pip` install of the locks is no longer
  offered; `pip install -e ".[dev,s3]"` stays as the unlocked fallback on macOS and Windows.
- The sidecars' pins now resolve together with the API's, so a sidecar cannot keep a version
  of a shared library that the API has moved past.
- An extension tree still adds its own `requirements-extension.txt`, generated against the
  core lock and installed on top of it.
- **Revisit if** a sidecar needs a library version the API cannot use: it then moves out of the
  workspace into its own project and lock, as the SAST scanner did.

## Where it lives

- [pyproject.toml](gh:pyproject.toml), [kms/pyproject.toml](gh:kms/pyproject.toml),
  [ai/pyproject.toml](gh:ai/pyproject.toml) and [uv.lock](gh:uv.lock): the workspace and its lock
- [scripts/sast/](gh:scripts/sast/): the scanner's own project and lock
- [scripts/lock_python.py](gh:scripts/lock_python.py): the generator and the cutoff
- [tests/test_python_locks.py](gh:tests/test_python_locks.py): what the locks, images and
  workflows must hold to
