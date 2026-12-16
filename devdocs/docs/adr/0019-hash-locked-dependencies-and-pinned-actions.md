---
title: "ADR-0019: Third-party code is pinned by hash: SHA-pinned actions, digest-pinned images, hash-locked Python"
sidebar_label: "0019: Hash-locked dependencies, pinned actions"
sidebar_position: 19
sidebar_custom_props:
  area: "Operations and hardening"
description: "Why actions, container images and Python packages are pinned by hash, and how updates arrive."
---

# ADR-0019: Third-party code is pinned by hash: SHA-pinned actions, digest-pinned images, hash-locked Python

- **Status:** Accepted
- **Date:** 2026-06-29
- **Deciders:** Project maintainers

## Context

DossierMD handles health records, and the code that runs it includes a lot of code nobody
on the project wrote: GitHub Actions in CI and release workflows, container base images,
Python packages for the backend and sidecars, and npm packages for every frontend. A tag
or a version range names a moving target. If a maintainer account is taken over, or a tag
is moved, the next build silently runs the new code, with access to whatever the build
or the server holds. For CI that includes release signing; for the server it includes the
decrypted records.

The rule appeared on the first day, in the second commit (2026-06-29): "Always
tag github actions, containers, etc with SHA tags to avoid supply chain attacks swapping out
legit reviewed code with malicious code", with the first workflows' actions pinned to commit
SHAs. Container images gained digest pins from 2026-07-06. Python dependencies moved to
hash-checked locks on 2026-10-11, with
`python-lock.toml`, `scripts/lock_python.py` and `--require-hashes` installs.

## Options considered

### Version tags and ranges

The default in most projects. Readable and easy to update. Whatever the tag points to at
build time is what runs.

### Exact versions without hashes

Stops silent upgrades, but a replaced artefact under the same version (on a compromised or
misconfigured index) still installs.

### Pin every third-party artefact by content hash

Actions by commit SHA, images by `sha256` digest, Python packages by exact version and
artefact hash, npm by lockfile integrity hashes. Updates become explicit, reviewable
changes.

## Decision

We pin every piece of third-party code by hash.

- **GitHub Actions** are referenced by full 40-character commit SHA, with the version in a
  comment (for example `actions/checkout@<sha> # v7.0.1`). No workflow uses a tag.
- **Container images** in `docker-compose.yml`, the Dockerfiles and CI service containers are
  pinned by `@sha256:` digest, with the tag kept for readability.
- **Python dependencies** are locked with exact versions and artefact hashes in the
  `requirements*.txt` files and each sidecar's `requirements.lock.txt`, and installed with
  `pip install --require-hashes --no-deps`. `scripts/lock_python.py` regenerates them with
  a pinned resolver. It keeps existing pins unless run with `--upgrade`, and resolves only
  artefacts published before a recorded cutoff in `python-lock.toml`; `--upgrade` moves that
  cutoff to seven days before the current time, so a brand-new release is never picked up on
  the day it appears. `--check` is CI's read-only freshness test. The locks target Python
  3.14 on Linux (amd64 and arm64), matching the images.
- **npm dependencies** are installed from each frontend's committed `package-lock.json`.
- **Updates arrive as reviewed changes.** Dependabot proposes action, npm, Gradle and image updates
  on a schedule with a cooldown. Python version updates are generated with
  `lock_python.py --upgrade` instead, because rewriting the hash locks without the generator
  breaks them; Dependabot security updates still open for Python.

## Consequences

- A moved tag or a replaced artefact can't change what we build or run. Release images are
  further signed and deployed by digest ([ADR-0030](/adr/0030-signed-digest-pinned-releases)).
- Every update is a diff someone can read, and every pin is a little more maintenance.
  Security fixes don't arrive on their own: a lock refresh or a reviewed bump has to land,
  and an urgent fix newer than the cutoff needs a recorded per-package exception in
  `python-lock.toml`.
- The hash locks only install on the supported platform. On macOS or Windows, contributors
  use Docker or an unlocked editable install, which does not verify hashes.
- Two tools pinned in two places (for example a linter in the project config and the git
  hooks) can drift; such pins get their own drift tests.
- SHA pinning of actions is held mainly by review and by Dependabot's SHA-aware updates.
  Tests reject an unpinned action in some workflows, not in all of them.
- **Revisit if** the ecosystems offer verified provenance (signed attestations checked at
  install time) that makes per-artefact hashes redundant.

## Where it lives

- [.github/workflows/](gh:.github/workflows/): SHA-pinned actions
- the Dependabot configuration: the update schedule and cooldowns
- [docker-compose.yml](gh:docker-compose.yml) and [Dockerfile](gh:Dockerfile): digest-pinned
  images and `--require-hashes` installs
- [python-lock.toml](gh:python-lock.toml) and [scripts/lock_python.py](gh:scripts/lock_python.py):
  the Python lock generator and its cutoff
- [requirements.txt](gh:requirements.txt), [kms/requirements.lock.txt](gh:kms/requirements.lock.txt)
  and [ai/requirements.lock.txt](gh:ai/requirements.lock.txt): the locks
- [tests/test_python_locks.py](gh:tests/test_python_locks.py) and
  [tests/test_ruff_pin_drift.py](gh:tests/test_ruff_pin_drift.py)
