---
title: "ADR-0069: Public releases publish signed multi-architecture images"
sidebar_label: "0069: Signed release images"
sidebar_position: 68
sidebar_custom_props:
  area: "Operations and hardening"
description: "A release tag builds every image for amd64 and arm64, pushes it to GHCR, scans and signs it by digest with an SBOM attached, and names every digest in the signed release map."
---

# ADR-0069: Public releases publish signed multi-architecture images

- **Status:** Accepted
- **Date:** 2026-12-17
- **Deciders:** Project owner

## Context

[ADR-0064](/adr/0064-public-releases-signed-from-tags) made a release a signed map of the tag and
its commit, and published no images: a self-hoster built every image from the checkout. That
kept the first public release small, but it is not what self-hosters expect. Building the AI
image alone takes a large machine and a long time, an install on a small arm64 board has to
build everything natively, and two installs of the same tag can end up with different bytes.
Most self-hosted projects publish images that an install pulls.

## Options considered

### Keep building from source only

Nothing to publish or sign beyond the map. Every install pays the build cost, and nobody can
check that the image they run is the one the project scanned.

### Publish images tagged by version, unsigned

Simple to pull. A tag can be moved, and nothing ties the pulled bytes to the reviewed workflow.

### Publish images signed by digest, named in the signed map

The release workflow builds each image for linux/amd64 and linux/arm64 on a runner of that
architecture, pushes it by digest, scans it, joins the two into one index and signs the index
with cosign in keyless mode. The signed release map names every index digest. Version tags are
added last, as a convenience.

## Decision

A `vX.Y.Z` tag on the public repository publishes signed multi-architecture images.

- `publish-release.yml` (renamed from `release-sign.yml`) runs on the tag push, in the public repository
  only. It first refuses a tag whose commit is not on the default branch, and a tag that any
  version file (`pyproject.toml`, every `package.json` and its lock file) disagrees with.
- It builds every image the repository makes (`scripts/scan_images.py` `BUILT`) for amd64 and
  arm64 and pushes each to `ghcr.io/dossiermd/dossiermd-<name>` by digest only. BuildKit attaches
  an SBOM and build provenance to each image.
- Each pushed digest is scanned with Trivy and fails the release on a CRITICAL finding that has a
  fix, as the hosted release does ([ADR-0030](/adr/0030-signed-digest-pinned-releases)).
- The two digests of each image are joined into one index, which is signed with `cosign sign`
  under the identity of `publish-release.yml` at the tag. `release.json` gains a `components` map of
  every index digest and is signed as before.
- The workflow verifies the map and every image with the commands a self-hoster runs. Only then
  does it add the tags `X.Y.Z`, and `X.Y` and `latest` when this is the newest release, and
  publish the GitHub release.
- Run by hand, the workflow is a dry run: it builds and scans every image on both architectures
  and publishes nothing.
- Building from source stays supported. Compose can run published images or local builds.

The main reason is that an install can pull the exact bytes the project built, scanned and
signed, on either architecture, and check that with one command.

## Consequences

- A self-hoster pulls images instead of building them, and can verify each one with cosign
  against the map. The steps are in [Verify a release](/how-to/security/verify-a-release).
- The signing identity is now `publish-release.yml` at the tag. Releases signed by `release-sign.yml`
  (none were published) would need the old identity.
- A release takes longer and uses more runner time: fourteen image builds, half of them on arm64
  runners. The dry run lets a maintainer find an architecture-specific failure before tagging.
- GHCR packages are created private on the first push. A maintainer makes each one public once.
- A version tag on an image is still movable by anyone with push rights to the packages.
  Verification works on the digest in the signed map, never on the tag.
- The version number is typed by hand in every version file, and the tag must match all of
  them, so a release starts with a pull request that bumps them.

## Where it lives

- The release workflow: [`publish-release.yml`](gh:.github/workflows/publish-release.yml)
- The version check and the Android version code: [`scripts/release_version.py`](gh:scripts/release_version.py)
- The image list and the scanner: [`scripts/scan_images.py`](gh:scripts/scan_images.py)
