---
title: "ADR-0017: Shared client logic is kept as paired twins, pinned by shared vectors"
sidebar_label: "0017: Shared logic twins"
sidebar_position: 17
sidebar_custom_props:
  area: "Platform and architecture"
description: "Why shared client logic is written once per client language and pinned by the same test vectors on every platform."
---

# ADR-0017: Shared client logic is kept as paired twins, pinned by shared vectors

- **Status:** Accepted
- **Date:** 2026-06-29
- **Deciders:** Project maintainers

## Context

DossierMD encrypts health data on the server under each family's key
([ADR-0004](/adr/0004-per-family-envelope-encryption)), and only the audited boundary opens
it ([ADR-0008](/adr/0008-one-audited-plaintext-boundary)). The server can't run SQL over
Tier-1 values, so a lot of computation happens on the clients, after the data arrives
decrypted: workout volume and estimated one-rep maxes, nutrient totals against reference
intakes, supplement adherence, readiness scores, chart windows and axis ticks, lab flag
previews, label maps and help copy.

The same rule now exists in TypeScript (web), Kotlin (Android) and Swift (iOS). If the three
copies disagree, the same person sees a different number on their phone and their laptop.
In a medical record that is worse than a cosmetic bug: a lab result can read "normal" on
one platform and "high" on another, or a dose can count as missed.

The first commit's contributor rules already named this pattern. Literal parity tests
followed on 2026-07-06 (`TwinLogicTest.kt`). Shared JSON fixtures read by every suite began
in September 2026 and became the normal form from October 2026.

## Options considered

### Push the logic to the server

The cleanest answer where it is possible, and the project prefers it for anything Tier-0.
For Tier-1-derived maths it would mean decrypting more on the server for every view, and it
would leave the offline mobile apps ([ADR-0031](/adr/0031-encrypted-offline-vault-on-phones))
and the offline archive viewer ([ADR-0033](/adr/0033-offline-viewer-in-every-archive))
unable to compute anything.

### One shared implementation compiled for every client

One definition. It needs a cross-language toolchain (for example Kotlin Multiplatform, or
a JavaScript engine on the phones) and reshapes both mobile apps around it.

### Separate implementations with no discipline

Fast to write. Drift is guaranteed.

### Paired twins with cross-references and shared test vectors

Each client keeps its own idiomatic copy. Every copy names its counterparts, all copies
change in the same unit of work, and the same literal inputs and expected outputs are
asserted on every platform.

## Decision

We keep shared client logic as **twins**:

- A twin is one rule implemented once per client: `web/src/lib/<name>.ts` ↔ Android
  `ui/<Name>.kt` ↔ iOS `UI/<Name>.swift`, with the same function and constant names
  ([ADR-0028](/adr/0028-ios-port-with-naming-parity)). Where the server computes the same
  thing, a Python member joins the twin.
- Each file carries a comment naming its counterparts, and the root contributor guide keeps
  the list. Changing one half without the others in the same unit of work is not allowed.
- Every twin is pinned by **the same vectors** on every platform. Older twins use literal
  cases copied into `schedule.test.ts`, `TwinLogicTest.kt` and `TwinLogicTests.swift`. Newer
  twins read one versioned JSON fixture in `tests/fixtures/` (for example
  `account_format_v1.json` for date and time formatting), which the web tests, the Android
  test resources, the iOS test bundle and, where relevant, pytest all load. Some suites also
  fail when a fixture table goes unread (the medication supply twin does this), so a skipped
  case is noticed.
- User-facing copy that must read the same on every client (help articles, refusal
  messages, labels) is a twin too.
- Logic that can be computed on Tier-0 data belongs on the server, once.

## Consequences

- The same input gives the same output on every patient surface, and a change to one copy
  fails the others' tests until they are updated. The offline viewer imports the web copy
  by source, so it agrees by construction.
- Each change to a twin is three or four edits plus a vector update. Contributors need to
  find the twins before they change anything; the reference page lists them.
- Exact agreement needs care with language differences: floor-modulo rather than `%`, UTF-16
  ordering, locale-free number formatting, half-up rounding on doubles, and date arithmetic
  on ISO day numbers instead of device time zones. Several twins record these rules in their
  headers.
- Most Swift halves are pinned by tests that have not yet run in CI
  ([ADR-0028](/adr/0028-ios-port-with-naming-parity)). Until they do, web and Android are
  the executed check.
- Some twins deliberately differ in small, documented ways (for example a platform-specific
  name for the phone's health store). Those differences are written beside the twin, never
  left implicit.
- **Revisit if** the number of twins makes a shared implementation cheaper than the
  discipline, or if more of the logic can move to Tier-0 server code.

## Where it lives

- [tests/fixtures/](gh:tests/fixtures/): the shared vectors
- [android/app/src/test/java/com/dossiermd/TwinLogicTest.kt](gh:android/app/src/test/java/com/dossiermd/TwinLogicTest.kt)
  and [ios/DossierMDTests/TwinLogicTests.swift](gh:ios/DossierMDTests/TwinLogicTests.swift):
  the native parity suites
- [web/src/lib/](gh:web/src/lib/): the web halves and their `*.test.ts` suites
- [android/app/build.gradle.kts](gh:android/app/build.gradle.kts) and
  [ios/project.yml](gh:ios/project.yml): where the fixtures are wired into the native tests
- [Shared logic twins](../reference/shared-logic-twins.md) (the list) and
  [Change shared client logic](../how-to/contributing/change-shared-client-logic.md)
