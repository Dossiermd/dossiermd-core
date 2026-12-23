---
title: "Change shared client logic (twins)"
sidebar_label: "Change a twin"
sidebar_position: 4
description: "Find every copy of a piece of client logic, change all of them together, and prove they still agree."
---

# Change shared client logic (twins)

Use this guide when you change client-side logic that exists on more than one platform: a
calculation, a formatter, a label map, a parser or a piece of user-facing copy. The web, Android
and iOS apps are written in three languages, so the same rule is implemented once per language.
We call each set of copies a **twin**. A twin can also include a Python copy on the server, and
web files that the offline viewer imports by source.

Why the project keeps twins instead of one shared library is in
[Cross-platform parity and shared logic](../../explanation/design/cross-platform-parity.md) and
[ADR-0017](/adr/0017-shared-logic-twins). The full list is the
[shared logic twins reference](../../reference/shared-logic-twins.md).

:::warning[The rule]
Change every copy of a twin in the same pull request. If one copy cannot change yet, file an issue
for the gap (see below). A twin that drifts gives a different answer on each platform for
the same data, and nothing at runtime reports it.
:::

## An example twin

The six-digit email verification code is cleaned the same way in four places. Each copy keeps
only the ASCII digits 0 to 9, because "strip whitespace" means something different in each
language:

| Platform | Function |
| --- | --- |
| Web | [`normalizeCode` in web/src/lib/emailVerification.ts](gh:web/src/lib/emailVerification.ts#normalizeCode) |
| Android | [`normalizeCode` in ui/EmailVerification.kt](gh:android/app/src/main/java/com/dossiermd/ui/EmailVerification.kt#normalizeCode) |
| iOS | [`normalizeCode` in UI/EmailVerification.swift](gh:ios/DossierMD/UI/EmailVerification.swift#normalizeCode) |
| Server | [`normalize_code` in app/services/email_verification.py](gh:app/services/email_verification.py#normalize_code) |

Each copy carries a `TWIN:` comment that names the others, and the test vectors in
`emailVerification.test.ts`, `TwinLogicTest.kt` and `TwinLogicTests.swift` pin the same inputs
and outputs.

## Steps

1. Find every copy before you edit one. Twins carry a cross-reference comment that uses the `↔`
   character, so search for the file name or the function name next to it:

   ```bash
   git grep -n "↔" -- web/src/lib android/app/src/main ios/DossierMD app | grep -i "emailverification"
   ```

   The command prints the cross-reference lines from each copy. Also read the twin's entry in
   [shared/TWINS.md](gh:shared/TWINS.md) and in
   [the twins reference](../../reference/shared-logic-twins.md). Some twins have more members
   than their file header lists, for example a Python copy that a server-side resolver uses.

2. Find the shared test data. Many twins read one fixture file from
   [tests/fixtures/](gh:tests/fixtures/), named `<topic>_v1.json`. For example,
   `tests/fixtures/auth_messages_v1.json` holds the exact authentication copy, and the web,
   Android, iOS and backend suites all read it. Other twins pin the same literal vectors in each
   platform's test file instead.

3. Write the new behaviour as test cases first. If the twin has a fixture, add the cases to the
   fixture. If it pins literal vectors, add the same vectors to every platform's test file:
   `web/src/lib/<name>.test.ts`,
   [TwinLogicTest.kt](gh:android/app/src/test/java/com/dossiermd/TwinLogicTest.kt) (or the
   twin's own Android test class), and
   [TwinLogicTests.swift](gh:ios/DossierMDTests/TwinLogicTests.swift) (or the twin's own iOS test
   class).

4. Change every copy. Keep the structure of each copy close to the others: same function names
   (adjusted to the language's casing), same order of checks, same constants. Copy numbers and
   strings exactly. Do not re-derive a conversion factor or reword a sentence on one platform.

5. Keep the cross-reference comments correct. If you add a member, rename a function or move a
   file, update the `TWIN:` comment in every copy and the twin's entry in `shared/TWINS.md`.

6. Run each platform's tests:

   ```bash
   (cd web && npx vitest run src/lib/emailVerification.test.ts)
   (cd android && ./gradlew :app:testDebugUnitTest --tests 'com.dossiermd.TwinLogicTest')
   pytest tests/test_email_verification_service.py   # if the twin has a server member
   ```

   On a Mac, run the iOS tests too (see [Run the tests](run-the-tests.md#ios)).

7. If the twin lives in `web/src/lib/` or `shared/src/`, the offline viewer may bundle it.
   Rebuild the viewer and commit the dist if it changed. See
   [Rebuild the offline viewer](rebuild-the-offline-viewer.md).

8. In the pull request description, list every copy you changed and the tests you ran on each
   platform.

The tests for each copy pass, and the pull request names every copy.

## When a copy cannot change yet

Sometimes a platform has no counterpart yet, or you cannot build it. Do not leave the gap silent.
File an issue in the project's issue tracker, using the feature request issue template.
Name the twin, the platform that lags and what it needs. Then link the issue from the pull request.

## iOS twin tests

The iOS test lane runs every XCTest in `DossierMDTests` on a macOS runner for a pull request that
touches the iOS app. It does not block a merge until the known failures in
`ios/known-test-failures.txt` are fixed, so read its summary: it names any failure your change
added. If you have a Mac, running `xcodebuild test` before you push saves a round trip.

## Prefer one copy on the server

A twin exists because the logic runs on the client. Calculations over Tier 1 data, such as workout
volume, day totals and adherence, stay on the clients by design: the server would have to decrypt
the data to compute them. If the logic needs only Tier 0 data, which the server stores
unencrypted, consider moving it to the backend instead. Then there is one definition and no twin
to keep in step. See [Data tiers and the processing opt-out](../../explanation/security/data-tiers.md).
