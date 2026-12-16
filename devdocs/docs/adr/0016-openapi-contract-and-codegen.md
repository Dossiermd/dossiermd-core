---
title: "ADR-0016: openapi.json is the contract; web types are generated, mobile DTOs are reconciled"
sidebar_label: "0016: OpenAPI contract and codegen"
sidebar_position: 16
sidebar_custom_props:
  area: "Platform and architecture"
description: "Why openapi.json is the committed API contract, web types are generated from it, and mobile DTOs are reconciled against it."
---

# ADR-0016: `openapi.json` is the contract; web types are generated, mobile DTOs are reconciled

- **Status:** Accepted
- **Date:** 2026-06-29
- **Deciders:** Project maintainers

## Context

One FastAPI backend serves the patient web app, the Android app, the operator console and,
later, the iOS app ([ADR-0001](/adr/0001-api-first-fastapi-backend)). Each client has its
own types for the API's requests and responses. When a backend model changes and a client
type doesn't, the result is a runtime bug: a renamed field quietly decodes as null on a
phone, or a web form posts a shape the server rejects. These bugs are invisible to each
client's own type checker.

FastAPI already produces an OpenAPI schema from the Pydantic models, so a machine-readable
description of the API existed. The question was how to make it the thing every client
follows, and how far to trust generated code on each platform. The first commit contains
`openapi.json`, `scripts/export_openapi.py`, the web `gen:api` script and
`scripts/gen_android_models.py`.

## Options considered

### Hand-written types on every client, kept in step by review

Nothing to set up. Drift is caught only by people, and only sometimes.

### Generate and compile client code on every platform

Full automation. On the web this works well. On Android, generated Kotlin is generic: it
can't express the client's own tuning, such as editor types with optional ids, enums read as
plain strings, or fields the client deliberately doesn't decode. Compiling it directly would push those choices back into the generator or
lose them.

### A committed contract, generated web types, and generated mobile references reconciled by diff

The contract is a reviewed file. The web compiles generated types. Mobile keeps hand-tuned
DTOs and uses a generated reference only to find drift.

## Decision

We treat `openapi.json` at the repository root as the versioned API contract.

- **Regenerate it after any change to a request or response model or an endpoint**, with
  `scripts/export_openapi.py`, and commit the diff. The diff is the reviewable record of an
  API change.
- **Web types are generated.** openapi-typescript reads the committed file into
  `web/src/lib/api.gen.ts` (`npm run gen:api` with `DM_OPENAPI_URL` set to `../openapi.json`,
  because the API does not serve its schema over HTTP), and new code uses `Schemas["FooOut"]` from
  `web/src/lib/schema.ts`. Some entries in `web/src/lib/types.ts` deliberately narrow the
  generated types (string-literal unions, optional ids for editor state); those are
  reconciled against the new generated file when the backend changes.
- **The operator console uses the same generated file.** `admin/src/lib/api.gen.ts` is a
  copy of the web one.
- **Android DTOs are hand-written and reconciled by diff.**
  `scripts/gen_android_models.py` writes `android/generated/ApiModels.generated.kt`, a
  reference outside the Android source set that is never compiled. The hand-written,
  Gson-tuned `data/ApiModels.kt` is updated to match.
- **iOS DTOs are hand-written Codable structs** that follow the Android names verbatim
  ([ADR-0028](/adr/0028-ios-port-with-naming-parity)).

## Consequences

- Every backend model change carries a fixed chain of follow-up work: regenerate the
  contract, the web types, the admin copy and the Android reference, then reconcile the
  Android and iOS DTOs. It is a lot of steps, and they are binding in the contributor rules.
- CI enforces most of the chain. A contract job in the post-merge CI workflow regenerates
  `openapi.json` and fails if the committed file differs, then regenerates the web and admin
  types and fails if those differ. `tests/test_contract.py` checks spec freshness inside the
  backend suite, which also runs before merge, and
  asserts that the integration surface (device sync, file import, CGM pull) stays present.
  On Android, `scripts/check_android_dtos.py` fails when a hand-written DTO declares a field
  the contract class no longer has. It does not flag omitted fields or type differences,
  because both are intentional.
- The Android reference drift check is advisory, and there is no generated reference for
  iOS. Mobile drift outside the checked cases still depends on review.
- `openapi.json` is large and changes often, so pull requests that touch models carry big
  generated diffs. Reviewers read the contract diff and skim the generated files.
- The public developer API has its own schema and stability promise, separate from this
  internal contract ([ADR-0029](/adr/0029-public-api-with-personal-access-tokens)).
- **Revisit if** a Kotlin or Swift generator can express the clients' tuning well enough
  to compile directly. That would remove the reconcile step.

## Where it lives

- [openapi.json](gh:openapi.json): the contract
- [scripts/export_openapi.py](gh:scripts/export_openapi.py): regenerates it
- [web/src/lib/api.gen.ts](gh:web/src/lib/api.gen.ts) and
  [web/src/lib/schema.ts](gh:web/src/lib/schema.ts): generated web types
- [admin/src/lib/api.gen.ts](gh:admin/src/lib/api.gen.ts): the console's copy
- [scripts/gen_android_models.py](gh:scripts/gen_android_models.py) and
  [android/generated/ApiModels.generated.kt](gh:android/generated/ApiModels.generated.kt):
  the Android reference
- [android/app/src/main/java/com/dossiermd/data/ApiModels.kt](gh:android/app/src/main/java/com/dossiermd/data/ApiModels.kt):
  the shipped Android DTOs
- [scripts/check_android_dtos.py](gh:scripts/check_android_dtos.py) and
  [tests/test_contract.py](gh:tests/test_contract.py): the drift guards
- [The API contract and code generation](../explanation/design/api-contract.md) and
  [Change an API endpoint or model](../how-to/contributing/change-the-api.md)
