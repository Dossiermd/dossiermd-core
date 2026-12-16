---
title: "Change an API endpoint or model"
sidebar_label: "Change the API"
sidebar_position: 3
description: "Regenerate the API contract and every client's types after you add or change an endpoint or a request or response model."
---

# Change an API endpoint or model

Use this guide whenever you add, remove or change a FastAPI endpoint, or a Pydantic model that an
endpoint takes or returns. The committed file [openapi.json](gh:openapi.json) is the API contract.
Three clients derive their types from it, so a backend change is not finished until the contract
and all three client copies match it.

The reasons behind the contract and the code generation are in
[The API contract and code generation](../../explanation/design/api-contract.md) and
[ADR-0016](/adr/0016-openapi-contract-and-codegen).

## The chain

The chain goes from the running app's schema to each client's types:

```mermaid
flowchart TB
  A["FastAPI app<br/>(app/)"] -->|export_openapi.py| B["openapi.json"]
  B -->|openapi-typescript| C["web/src/lib/api.gen.ts"]
  C -->|copy| D["admin/src/lib/api.gen.ts"]
  B -->|gen_android_models.py| E["android/generated/<br/>ApiModels.generated.kt"]
  E -.->|"reconcile by hand"| F["Android data/ApiModels.kt"]
  F -.->|"port by hand"| G["iOS Data/ApiModels*.swift"]
```

The solid arrows are generated. The dotted arrows are hand-written code that you update to match:
the Android DTOs are tuned for Gson and kept by hand, and the iOS DTOs follow the Android names
one for one.

## Steps

1. Make the backend change in `app/`, with its tests.

2. Regenerate the contract. In a native environment, from the repository root:

   ```bash
   python scripts/export_openapi.py
   ```

   The script prints `wrote …/openapi.json — N paths, M schemas`.

   With Docker, run the script in a one-off API container that mounts your checkout. The API
   image does not contain `scripts/`, so `docker compose exec` into the running container does
   not work:

   ```bash
   docker compose run --rm -T --no-deps --user "$(id -u):$(id -g)" \
     -e PYTHONPATH=/srv -v "$PWD:/srv" -w /srv \
     api python scripts/export_openapi.py
   ```

3. Regenerate the web types from the committed contract. This is the command CI checks against:

   ```bash
   cd web
   npx openapi-typescript ../openapi.json -o src/lib/api.gen.ts
   cd ..
   ```

   Do not use `npm run gen:api` in `web/`. It fetches the schema over HTTP
   (`DM_OPENAPI_URL`, default `http://localhost:7400/openapi.json`), and the API refuses that path
   in every environment, so the command fails.

4. Copy the web types to the operator console. The console uses the same contract:

   ```bash
   cp web/src/lib/api.gen.ts admin/src/lib/api.gen.ts
   ```

5. Update the web code that uses the changed shapes. For new DTOs, use the generated type
   through [web/src/lib/schema.ts](gh:web/src/lib/schema.ts) (`Schemas["FooOut"]`) instead of
   writing the shape by hand. Some entries in [web/src/lib/types.ts](gh:web/src/lib/types.ts)
   deliberately narrow a generated type, for example to a union of string literals. Check each one
   that covers a changed model against the new `api.gen.ts`.

6. Regenerate the Android reference. It is pure Python and needs no dependencies:

   ```bash
   python3 scripts/gen_android_models.py
   ```

   This rewrites [android/generated/ApiModels.generated.kt](gh:android/generated/ApiModels.generated.kt).
   That file sits outside the Android source set and is never compiled. It is a reference to diff
   against.

7. Compare the reference with the hand-written DTOs and update
   [ApiModels.kt](gh:android/app/src/main/java/com/dossiermd/data/ApiModels.kt) to match:

   ```bash
   git diff android/generated/ApiModels.generated.kt
   ```

   Add new fields the app reads, rename renamed fields, and remove fields the contract dropped.
   Keep the client's deliberate differences: enums are often `String`, unused fields are omitted,
   and some classes have client names.

8. Check that no hand-written Android field points at a field the contract no longer has:

   ```bash
   python3 scripts/check_android_dtos.py
   ```

   The script prints `Android DTOs in sync: …`. The Android pre-merge gate runs it and fails on
   drift, because a renamed field would otherwise decode to `null` on the phone with no error.

9. Port the same change to the iOS DTOs in `ios/DossierMD/Data/ApiModels*.swift`. Keep the Kotlin
   type and property names (snake_case properties, no `CodingKeys`), as
   [ios/PORTING.md](gh:ios/PORTING.md) describes.

10. Run the contract test:

    ```bash
    pytest tests/test_contract.py
    ```

    `test_openapi_matches_committed_contract` compares the live app's schema with the committed
    `openapi.json`. It passes when every path and schema matches.

11. Commit the backend change, `openapi.json`, both `api.gen.ts` files, the Android reference and
    the DTO changes on all three clients together. The diff of `openapi.json` is the reviewable
    record of the API change.

## What CI checks

| Check | Where | Blocks |
| --- | --- | --- |
| Live schema equals committed `openapi.json` (`tests/test_contract.py`) | backend pre-merge gate | yes |
| No stale hand-written Android field (`check_android_dtos.py`) | Android pre-merge gate, when Android files or `openapi.json` change | yes |
| `openapi.json` stays compatible with released clients ([`check_openapi_compat.py`](gh:scripts/check_openapi_compat.py)) | API compatibility pre-merge gate | once it is a required check |

No gate regenerates the web and admin `api.gen.ts` or the Android reference and compares them
with the committed copies, so a stale copy can merge unnoticed. Regenerate all three in the same
pull request.

## Keep released clients working

An installed Android or iOS app, an integration and a script with an API key keep calling the
API they were built against. Every pull request therefore compares `openapi.json` with the copy
at its merge base, for the internal contract and for the public `/api/v1` contract (finding ids
prefixed `v1:`). The check fails on:

- a removed operation or success status
- a removed response field, or one that became optional or nullable
- a changed response type
- a new required parameter, request body or body field
- a removed body field where extra fields are refused
- a request type, enum value or union member that is no longer accepted
- a tightened length or range, including a limit added where there was none

Schemas are compared by shape, so renaming one is not a change. A response enum that gains a
value is printed as a warning and does not fail.

Prefer a compatible change: keep the old field and add the new one beside it, and make new
request fields optional. Clients state what they can handle in `X-Client-Capabilities`
([ADR-0062](/adr/0062-client-version-signal-and-minimum-version)), so a handler can serve the old
shape to a client without the new capability.

If a break is intended:

1. Run the check.

   ```bash
   python scripts/check_openapi_compat.py --base origin/main:openapi.json --head openapi.json
   ```

   It prints one line for each finding.

2. Add an entry for each line to [`openapi-compat-allowlist.json`](gh:openapi-compat-allowlist.json),
   in the same pull request.

   ```json
   {"change": "<the exact line>", "reason": "<why released clients are safe>", "added": "2026-12-05"}
   ```

3. Run the check again. It prints `OpenAPI compatibility: OK.`

An entry without a reason, or a duplicate entry, fails the check. An entry that matches nothing
is reported and allowed: the file is a record of reviewed breaks, and an entry stops matching
once its pull request has merged.

## If the change is user-facing

A new field or endpoint usually has a screen behind it. The rest of the work is in
[Ship a feature on every client](ship-a-feature-on-every-client.md): the same change on web,
Android and iOS, the archive and the offline viewer, and the security rules for new data paths.
If the endpoint is part of the public `/api/v1`, it is a separately mounted app with its own
schema; see [The public API and MCP servers](../../explanation/architecture/public-api-and-mcp.md).
