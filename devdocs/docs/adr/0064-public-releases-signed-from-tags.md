---
title: "ADR-0064: Public releases are signed in the public repository, from the release tag"
sidebar_label: "0064: Public releases signed from tags"
sidebar_position: 64
sidebar_custom_props:
  area: "Operations and hardening"
description: "A release of the public code is a version tag in the public repository; a workflow there signs a map of the tag and its commit, and self-hosters verify that signature before they build."
---

# ADR-0064: Public releases are signed in the public repository, from the release tag

- **Status:** Superseded by [ADR-0068](/adr/0068-signed-multi-architecture-release-images)
- **Date:** 2026-12-13
- **Deciders:** Project owner

## Context

[ADR-0030](/adr/0030-signed-digest-pinned-releases) has the release workflow build every image
once, sign it by digest, and sign a release map, under the identity of that workflow on the
`master` branch of the repository the project developed in. That workflow builds the images the
hosted service runs, so it stays with the hosted service.

[ADR-0063](/adr/0063-public-core-in-two-repositories) makes the public repository the home of the
code a self-hoster runs. A self-hoster who installs with Docker Compose builds the images from a
checkout and never runs the project's images. What they need to check is that the tag they
check out is the commit the project released, and they should be able to check it against the
repository they actually cloned.

## Options considered

### Keep releasing from the hosted service's repository

The signature would name a repository the self-hoster cannot read, and the release would appear
in a different place from the code. Verification would rest on an identity nobody outside the
project can inspect.

### Push the code now, decide on releases later

Simple for now, but the first public tag would carry no signature to check, and the install
guides would have nothing to point to.

### Sign a release map in the public repository, from the tag

A workflow in the public repository runs when a `v*` tag is pushed, signs a small map of the
release (the tag and its commit) with cosign in keyless mode, and attaches it to the GitHub
release. The certificate names the public repository, the workflow and the tag.

## Decision

We release the public code from the public repository.

- A release is a `vX.Y.Z` tag on the public repository.
- The workflow `release-sign.yml` runs on that tag push, in the public repository only. It
  writes `release.json` (`version`, `source_sha`), signs it with `cosign sign-blob` in keyless
  mode under GitHub's OIDC identity for that workflow at that tag, checks the signature with the
  same command a self-hoster runs, and publishes the GitHub release with `release-envelope.zip`.
- The project publishes no images for self-hosters. Compose builds them from the checkout, so
  the signed commit is the thing to check.
- ADR-0030 still governs the images the hosted service runs. Its release workflow and identity
  are no longer what a self-hoster verifies.

The main reason is that the self-hoster checks a signature from the repository they cloned, for
the tag they build, with nothing else to trust.

## Consequences

- A self-hoster verifies a release with cosign, `jq` and the clone they already have. The steps
  are in [Verify a release](/how-to/security/verify-a-release).
- Anyone who can push a `v*` tag to the public repository can make a signed release. Tag pushes
  must stay limited to the maintainers, and a tag protection rule should enforce it.
- The signing identity names the tag, not a branch, so a verifier must set the tag they expect.
- Releases from before the public repository (up to `v0.1.4`) are not in the public history and
  carry no signature a self-hoster can check.
- If the project later publishes images for self-hosters, they are signed by this workflow and
  added to the map, and this record is superseded.
