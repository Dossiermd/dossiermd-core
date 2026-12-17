---
title: "Verify a release"
sidebar_label: "Verify a release"
sidebar_position: 2
description: "Check that a DossierMD release tag names the commit the project's release workflow signed, and that an image you pull is one it published, using cosign and the signed release map."
---

# Verify a release

This guide is for self-hosters and auditors who want to confirm that a DossierMD release tag is
the one the project released. It checks the signed release map with the same identity rules the
release workflow applies to its own output, and then checks an image you pull. The decision
behind this is [ADR-0068](/adr/0068-signed-multi-architecture-release-images).

## What a release carries

When a tag `vX.Y.Z` is pushed to the public repository, the release workflow
([`publish-release.yml`](gh:.github/workflows/publish-release.yml)):

1. refuses the tag unless its commit is on the default branch and every version file states the
   same version
2. builds every image for linux/amd64 and linux/arm64, pushes each to
   `ghcr.io/dossiermd/dossiermd-<name>` by digest, and scans it
3. joins the two architectures of each image into one index and signs the index with
   `cosign sign` in keyless mode, under GitHub's OIDC identity for that workflow at that tag. Each
   image carries an SBOM and build provenance.
4. writes `release.json`, the release map: the tag (`version`), the commit it names
   (`source_sha`) and every image's index digest (`components`), and signs it with
   `cosign sign-blob` into the Sigstore bundle `release.sigstore.json`
5. checks the map and every image with the commands on this page, and stops if they fail
6. tags each image `X.Y.Z` (and `X.Y` and `latest` for the newest release), and publishes the
   GitHub release with the asset `release-envelope.zip`, which holds the map and its bundle. The
   release notes state the SHA-256 of `release.json`, the commit and the images.

The workflow signs nothing anywhere else: not in a fork, and not for a branch. You can pull the
published images or build them from the checkout; this page covers both.

The tag is annotated but not itself signed. The signature on the map is what ties the tag to the
commit.

## Before you start

You need:

- [cosign](https://docs.sigstore.dev/cosign/system_config/installation/) 3 or later, `jq`,
  `unzip` and `sha256sum`. The release workflow signs with cosign 3, in the Sigstore bundle
  format; an older cosign may not read it.
- the GitHub CLI `gh`, or a browser to download the release asset
- a clone of the repository with the tags fetched (`git fetch --tags`)

## 1. Download the release envelope

1. Set the release you want to check:

   ```bash
   VERSION=v0.2.0
   ```

2. Download the envelope from the GitHub release, into a folder outside the clone:

   ```bash
   gh release download "$VERSION" --repo Dossiermd/dossiermd-core --pattern release-envelope.zip
   ```

3. Unpack it into an empty directory:

   ```bash
   unzip release-envelope.zip -d envelope
   ```

You should see `release.json` and `release.sigstore.json` in `envelope/`.

## 2. Verify the map's signature

1. Set the identity the signature must carry:

   ```bash
   SOURCE_SHA=$(jq -r .source_sha envelope/release.json)
   SIGNER=https://github.com/Dossiermd/dossiermd-core/.github/workflows/publish-release.yml@refs/tags/$VERSION
   ISSUER=https://token.actions.githubusercontent.com
   ```

2. Verify the map:

   ```bash
   cosign verify-blob \
     --bundle envelope/release.sigstore.json \
     --certificate-identity "$SIGNER" \
     --certificate-oidc-issuer "$ISSUER" \
     --certificate-github-workflow-repository Dossiermd/dossiermd-core \
     --certificate-github-workflow-ref "refs/tags/$VERSION" \
     --certificate-github-workflow-sha "$SOURCE_SHA" \
     envelope/release.json
   ```

You should see `Verified OK`. Any other result means the map was not signed by the release
workflow for that tag at that commit. Stop, and do not use the release.

## 3. Check the map against your checkout

1. Check that the map names the release you asked for:

   ```bash
   jq -r .version envelope/release.json      # must equal $VERSION
   ```

2. In the clone, print the commit the tag points to:

   ```bash
   git rev-parse "$VERSION^{commit}"         # must equal $SOURCE_SHA
   ```

3. Hash the map:

   ```bash
   sha256sum envelope/release.json
   ```

   The hash must match the one in the release notes, after "release.json sha256".

If any of these differ, do not build the release.

## 4. Check an image you pull

The map names each image by digest. A version tag such as `0.2.0` can be moved by anyone with
push rights to the registry, so pull and check by the digest in the map.

1. Take an image's reference from the map, the API image here:

   ```bash
   IMAGE=$(jq -r .components.api envelope/release.json)
   echo "$IMAGE"        # ghcr.io/dossiermd/dossiermd-api@sha256:...
   ```

2. Verify its signature with the same identity as the map:

   ```bash
   cosign verify "$IMAGE" \
     --certificate-identity "$SIGNER" \
     --certificate-oidc-issuer "$ISSUER" \
     --certificate-github-workflow-repository Dossiermd/dossiermd-core \
     --certificate-github-workflow-ref "refs/tags/$VERSION" \
     --certificate-github-workflow-sha "$SOURCE_SHA" > /dev/null
   ```

   cosign prints the checks it made and exits with 0. Any error means the image was not signed by
   the release workflow for that tag. Do not run it.

3. To see what is inside, read the SBOM the build attached:

   ```bash
   docker buildx imagetools inspect "$IMAGE" --format '{{ json (index .SBOM "linux/amd64").SPDX }}'
   ```

Use the reference with its digest, not the tag, wherever you name the image, so what runs is
what you checked.

## 5. Check what Compose pulls

The checks above cover the code you build. Compose also pulls third-party images, such as the
database. List them:

```bash
docker compose config --images
```

Images that Compose builds from the checkout appear under local names. Every third-party image it
pulls from a registry is pinned by digest in [`docker-compose.yml`](gh:docker-compose.yml).

The Dockerfiles also name their base images by digest. The Python dependencies are installed
with `pip --require-hashes` from hash-locked requirement files, and the workflows pin
every third-party action and image by digest
([ADR-0019](/adr/0019-hash-locked-dependencies-and-pinned-actions)).

## Related pages

- [ADR-0068: Public releases publish signed multi-architecture images](/adr/0068-signed-multi-architecture-release-images)
- [Upgrade to a new release](../self-hosting/upgrade.md)
- [Report a security vulnerability](report-a-vulnerability.md)
