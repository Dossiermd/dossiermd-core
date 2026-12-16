---
title: "Rebuild the offline viewer"
sidebar_label: "Rebuild the viewer"
sidebar_position: 6
description: "Rebuild the committed offline viewer bundle after a change to its inputs, and keep the CI freshness check green."
---

# Rebuild the offline viewer

Every portable archive contains an offline viewer: a small React app that opens the archive from
disk with no server and no network. Its built files are committed at
[app/export/viewer_assets/](gh:app/export/viewer_assets/), so the backend, the CLI and the tests
never need Node. Use this guide to rebuild those files after you change anything they are built
from.

Why the build output is committed is in [ADR-0033](/adr/0033-offline-viewer-in-every-archive)
and [The offline archive viewer](../../explanation/architecture/offline-viewer.md).

## When to rebuild

Rebuild after a change to any of these, even a small one:

- anything under `viewer/`
- anything under `web/src/lib/`, because the viewer bundles those modules from source
- anything under `shared/src/`, for the same reason
- a dependency change in `viewer/`, `web/` or `shared/` (their `package.json` or lockfile)

A change to a test or a comment often leaves the output unchanged. Rebuild anyway and let the
diff decide. The pre-commit hook prints a reminder when you stage one of these inputs without the
dist; it does not block the commit.

## Steps

1. Use Node 24. CI builds with Node 24, and a different major version can produce different
   bytes:

   ```bash
   node --version
   ```

   The command prints `v24.` followed by the minor and patch version.

2. Install the three packages the build reads, if you have not already:

   ```bash
   npm --prefix shared ci
   npm --prefix web ci
   npm --prefix viewer ci
   ```

   The viewer type-checks the web source it imports, and that source resolves its own packages
   from `web/node_modules`.

3. Build from the repository root. The script builds `shared` first, then the viewer:

   ```bash
   npm run build:viewer
   ```

   The build writes into `app/export/viewer_assets/`.

4. Look at what changed:

   ```bash
   git status --short app/export/viewer_assets/
   ```

   If the command prints nothing, the dist did not change and there is nothing to commit. If it
   lists files, continue.

5. Commit the dist in the same commit as the source change that moved it. Include every file
   that changed, `viewer-manifest.json` and `THIRD-PARTY-LICENSES.txt` too:

   ```bash
   git add app/export/viewer_assets/
   ```

6. Run the viewer's own tests and the backend checks that read the committed manifest:

   ```bash
   (cd viewer && npm test)
   pytest tests/test_viewer_assets.py tests/test_viewer_emit.py
   (cd web && npx vitest run src/lib/viewerCoverage.test.ts)
   ```

   All three pass.

7. If you use the Docker stack and want to export an archive with the new viewer, rebuild the
   API image. The `api` service copies the dist into its image and does not mount it:

   ```bash
   docker compose up -d --build api worker
   ```

## The build is deterministic

The viewer build has no content hashes, no source maps and no timestamps, and the manifest is
written with sorted keys. Two builds of the same inputs on the same Node major give the same
bytes. That is what makes the CI check possible. If a change makes the output differ between two
identical builds, revert it rather than work around the check.

:::warning[Merge conflicts in the dist]
Never resolve a conflict in `app/export/viewer_assets/` by hand. `app.js` is a minified bundle,
and a textual merge produces a file that looks plausible and is broken. Resolve the conflicts in
the sources, then rebuild with `npm run build:viewer` and commit the result.
:::

## How CI checks it

The **Viewer gate** workflow ([viewer-gate.yml](gh:.github/workflows/viewer-gate.yml)) runs on
every ready pull request. If the pull request touches a viewer input, it rebuilds the viewer and
runs `git diff --exit-code` on `app/export/viewer_assets/`, in the step named "Committed viewer
dist is fresh (rebuild-and-diff)". A committed file that differs from the fresh build fails the
step with:

```text
app/export/viewer_assets/ is stale — run 'npm run build:viewer' and commit the dist.
```

A file the build produced but you did not commit also fails the step, with a message that names
the untracked files.

The gate then runs the viewer tests and opens a sample archive from `file://` in Chromium. It must
pass before merge. For the full list of gates, see
[Tests and CI gates](../../reference/ci-gates.md).

## If you add a section to the viewer

A new patient-facing domain must also appear in the viewer, or be excluded with a reason the
reader sees. The checklist is in
[Ship a feature on every client](ship-a-feature-on-every-client.md#backup-export-and-the-offline-viewer),
and the viewer's constraints (hash routing, a single classic script instead of ES modules, the
build-time module firewall in [viewer/build/plugins.ts](gh:viewer/build/plugins.ts)) are explained
in [The offline archive viewer](../../explanation/architecture/offline-viewer.md).
