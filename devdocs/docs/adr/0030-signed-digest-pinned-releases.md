---
title: "ADR-0030: Release images are built once, signed by digest, and deployed by digest"
sidebar_label: "0030: Signed, digest-pinned releases"
sidebar_position: 30
sidebar_custom_props:
  area: "Operations and hardening"
description: Why release images are built once, signed by digest, and verified by digest before they run.
---

# ADR-0030: Release images are built once, signed by digest, and deployed by digest

- **Status:** Accepted
- **Date:** 2026-07-17
- **Deciders:** Project maintainers

## Context

DossierMD's release images (the API, the AI sidecar, the KMS sidecar, the web edge and others)
are built in GitHub Actions and pushed to a container registry. A container tag such as
`sha-<commit>` or `latest` is a movable pointer: anyone with push rights to the registry, or a
compromised build, can point it at different bytes after the fact. Whatever deploys "the image
tagged X" trusts the registry at the moment of the pull.

The repository already pinned third-party actions and images by digest
([ADR-0019](/adr/0019-hash-locked-dependencies-and-pinned-actions)). The project's own images
needed the same property: the bytes that were built, scanned and reviewed are the bytes that
run, and nothing else can be substituted.

## Options considered

### Deploy by tag

Simple and conventional. A tag can be moved, so what runs depends on the registry's state at
pull time.

### Deploy by digest, unsigned

A digest (`repository@sha256:…`) names exact bytes. On its own it proves nothing about where
those bytes came from: a digest copied from a tampered registry is still a valid digest.

### Sign each image's digest with a keyless signature, and verify before use

Use Sigstore cosign with GitHub's OIDC identity, so there is no long-lived signing key to
steal. The signature binds the digest to the workflow, repository and branch that produced it.
Anything that deploys verifies that identity before using the digest.

## Decision

We build each release image once, sign its digest, and deploy only by verified digest.

- The release workflow builds every image and takes its digest from the build result itself.
  From then on it uses only `repository@sha256:…`, never a tag.
- It scans that digest for known vulnerabilities (Trivy) and fails on any critical finding
  that has a fix. Only an image that passes is signed.
- It signs the digest with `cosign sign` in keyless mode. The certificate identity is the
  repository's release workflow on the `master` branch, issued by GitHub's OIDC provider. A run
  from any other branch or fork builds and scans but signs nothing.
- Since 2026-11-13 the workflow also writes a single release map, `release.json`: every
  component's digest plus the hashes of the prebuilt web and console bundles, as canonical
  JSON. The map is signed as a blob under the same identity.
  The release verifier checks it: the map's
  signature, every image's signature and the asset hashes must all hold for one exact signer,
  the release workflow on `master` at the map's source commit.
- The verifier resolves components only through the verified map and refuses a digest whose
  signature doesn't match that identity. It never reads a tag.

## Consequences

- A moved tag or a substituted image in the registry fails verification: the digest would not
  match the map, or the signature would not match the workflow identity.
- There is no signing key to store, rotate or leak. Trust rests on GitHub's OIDC issuer and
  Sigstore's transparency log, and on who can push to `master`.
- An image built from a branch can be tested, but it has no signature, so it fails release
  verification.
- Upstream images we don't build (the ClamAV scanner) are pinned by digest in the map and
  scanned, but carry no signature of ours. We claim no vendor signature.
- Self-hosters who run Docker Compose build the project's images from source and don't use
  these signed images. The Compose file pins the third-party images it pulls by digest.

## Where it lives

- The release workflow: build, scan, sign and assemble the map
