---
title: "Make your first contribution"
sidebar_label: "First contribution"
sidebar_position: 3
description: "Change one sentence of a help article on web, Android and iOS, run the checks that cover it, and open a draft pull request."
---

# Make your first contribution

In this tutorial you make a small, real change from start to finish: you improve one sentence in
the in-app help, on all three patient apps, run the checks that cover it, and open a draft pull
request. It takes about an hour, most of it installing packages.

A help article is a good first change. It is low risk, and it teaches the two rules that shape
most work here. First, the web, Android and iOS apps each carry their own copy of the help text,
and the three copies must stay identical. Second, files in `shared/src/` also feed the offline
viewer, whose built output is committed, so you check whether it needs rebuilding.

## Before you start

You need:

- a GitHub account, and git
- Node 24 and npm
- Python 3 (any recent version; the pre-commit hook uses it to check Kotlin files)

The Android and iOS toolchains are optional for this tutorial. If you have them, you will run
their tests too. [Set up a development environment](../how-to/contributing/set-up-a-dev-environment.md)
has the details.

## 1. Get the code

1. Fork [the repository](https://github.com/Dossiermd/dossiermd-core) on GitHub, then clone your
   fork:

   ```bash
   git clone https://github.com/<your-account>/dossiermd-core.git dossiermd
   cd dossiermd
   ```

2. Install the root repository tools and turn on the git hooks:

   ```bash
   npm ci --ignore-scripts
   npx lefthook install --reset-hooks-path
   ```

3. Create a branch for the change:

   ```bash
   git switch -c help-care-team-wording
   ```

   Git prints `Switched to a new branch 'help-care-team-wording'`.

## 2. Install the web packages

1. Build the shared package, which holds the Help Center:

   ```bash
   npm --prefix shared ci
   npm --prefix shared run build
   ```

2. Install the web app and the offline viewer:

   ```bash
   npm --prefix web ci
   npm --prefix viewer ci
   ```

   Each command ends with a summary such as `added 1234 packages`.

## 3. Find the text on every client

The example change is in the **Care team** help article. Its second paragraph reads:

> Providers group by specialty, phone numbers are tap-to-call, and the directory is searchable
> from the global search.

"Providers group by specialty" is ambiguous. You will change it to "Providers are grouped by
specialty".

1. Search for the sentence in the three client source trees:

   ```bash
   grep -rn "Providers group by specialty" shared/src android/app/src/main ios/DossierMD
   ```

2. Check the output. It lists one line per client:

   ```text
   shared/src/help/content/care-admin.tsx:30:          Providers group by specialty, phone numbers are tap-to-call, and the directory is
   android/app/src/main/java/com/dossiermd/ui/help/HelpContent.kt:1965:                "Providers group by specialty, phone numbers are tap-to-call, and the directory is " +
   ios/DossierMD/Help/HelpContentB.swift:260:                "Providers group by specialty, phone numbers are tap-to-call, and the directory is " +
   ```

   The line numbers can differ if the files changed since this page was written.

The three files are:

| File | Used by |
| --- | --- |
| [shared/src/help/content/care-admin.tsx](gh:shared/src/help/content/care-admin.tsx#L29-L32) | the web app and the marketing site, through `@dossiermd/shared` |
| [android/…/ui/help/HelpContent.kt](gh:android/app/src/main/java/com/dossiermd/ui/help/HelpContent.kt#L1964-L1967) | the Android app |
| [ios/DossierMD/Help/HelpContentB.swift](gh:ios/DossierMD/Help/HelpContentB.swift#L259-L262) | the iOS app |

A help article on the phones is a list of blocks (`Block.Para`, `Block.Steps`, `Block.Callout`
and so on), and long strings are split over several lines with `+`. On the web it is JSX. The
words must be the same in all three.

:::tip[Search for short phrases]
A sentence can break across lines differently in each file, so search for a few words, not a
whole sentence.
:::

## 4. Make the change on all three clients

1. In `shared/src/help/content/care-admin.tsx`, change the paragraph to:

   ```tsx
   <p>
     Providers are grouped by specialty, phone numbers are tap-to-call, and the directory is
     searchable from the global search.
   </p>
   ```

   Keep the file's existing indentation.

2. In `android/app/src/main/java/com/dossiermd/ui/help/HelpContent.kt`, change the
   `Block.Para` to:

   ```kotlin
   Block.Para(
       "Providers are grouped by specialty, phone numbers are tap-to-call, and the directory is " +
           "searchable from the global search.",
   ),
   ```

3. In `ios/DossierMD/Help/HelpContentB.swift`, change the `.Para` to:

   ```swift
   .Para(
       "Providers are grouped by specialty, phone numbers are tap-to-call, and the directory is " +
           "searchable from the global search."
   ),
   ```

4. Search again to confirm no copy has the old wording:

   ```bash
   grep -rn "Providers group by specialty" shared/src android/app/src/main ios/DossierMD
   ```

   The command prints nothing.

5. Search for the new wording:

   ```bash
   grep -rn "Providers are grouped by specialty" shared/src android/app/src/main ios/DossierMD
   ```

   The command prints three lines, one per client.

No automated test compares this article across the three clients. Some articles are pinned by
tests, but most rely on the person making the change. That is why you searched every client
before and after the edit.

## 5. Run the checks

1. Run the web Help Center tests:

   ```bash
   cd web
   npx vitest run src/pages/HelpCenter.test.tsx
   cd ..
   ```

   Vitest reports every test as passed.

2. If you have the Python environment, run the backend tests that read help copy on every
   client. One of them checks that client copy describes encryption truthfully, which matters
   for this article's note about encryption:

   ```bash
   pytest tests/test_client_encryption_claims.py tests/test_help_search_twins.py
   ```

   Both files pass.

3. If you have the Android toolchain, run the Android help tests:

   ```bash
   cd android
   ./gradlew :app:testDebugUnitTest --tests 'com.dossiermd.ui.HelpSearchTest' --tests 'com.dossiermd.ui.HelpAdaptiveTest'
   cd ..
   ```

   Gradle ends with `BUILD SUCCESSFUL`.

4. If you have a Mac with Xcode, run the iOS tests as described in
   [Run the tests](../how-to/contributing/run-the-tests.md#ios). If you do not, say so in the pull
   request. That is normal for a first contribution.

## 6. Check the offline viewer

You changed a file under `shared/src/`, which is an input of the offline viewer. The viewer's
built files are committed in `app/export/viewer_assets/`, and CI fails if they are stale.

1. Check that you are on Node 24:

   ```bash
   node --version
   ```

2. Rebuild the viewer from the repository root:

   ```bash
   npm run build:viewer
   ```

3. Check whether the build changed anything:

   ```bash
   git status --short app/export/viewer_assets/
   ```

   For this change the command prints nothing. The viewer does not include the Help Center, so
   its output did not move. If it had listed files, you would commit them with your change.

The rule is about the inputs, not about your guess of the output: after a change under `viewer/`,
`web/src/lib/` or `shared/src/`, rebuild and let the diff decide.
[Rebuild the offline viewer](../how-to/contributing/rebuild-the-offline-viewer.md) explains why.

## 7. Commit

1. Review your change:

   ```bash
   git diff
   ```

   The diff shows the same wording change in the three files and nothing else.

2. Stage and commit it:

   ```bash
   git add shared/src/help/content/care-admin.tsx \
     android/app/src/main/java/com/dossiermd/ui/help/HelpContent.kt \
     ios/DossierMD/Help/HelpContentB.swift
   git commit -m "Clarify how the care team directory groups providers"
   ```

   The pre-commit hook runs. It checks the staged Kotlin file and skips the Python and CSS checks,
   because you staged neither. It also prints a reminder that you changed offline-viewer inputs
   without the viewer dist. You checked that in step 6, so the commit goes ahead. If the hook
   reports a real problem, fix it and commit again.

## 8. Open a draft pull request

DossierMD opens every pull request as a draft first. The pre-merge gates skip drafts, so the
draft is where review and fixes happen. A draft shows a failed `CI passed` check until it is
marked ready.

1. Push the branch to your fork:

   ```bash
   git push -u origin help-care-team-wording
   ```

2. Open a draft pull request against `main`. With the GitHub CLI:

   ```bash
   gh pr create --draft --base main
   ```

   Without it, open the link git printed and choose **Create draft pull request**.

3. Fill in the template. Under "What & why", say what you changed and why. In the checklist,
   confirm parity: the change is in all three clients. List the tests you ran, and the ones you
   could not run (for example, iOS).

4. Sign the contributor licence agreement. Read [CLA.md](gh:CLA.md), then post this comment on
   your pull request once:

   ```
   I have read the DossierMD CLA and I agree to it.
   ```

   The CLA check records your signature against your GitHub account. You sign once, for every
   later pull request too.

The pull request page shows it as a draft. No gate runs yet.

## 9. Review and merge

A reviewer reads the diff, checks that every client has the change, and may ask for edits. Push
fixes to the same branch; they appear in the pull request.

When the change is final, the pull request is marked ready for review (`gh pr ready <number>`).
That starts the pre-merge gates on the latest commit. Some gates run on every pull request.
Others run only when a pull request touches their inputs; this one touches `shared/`, `android/`
and `ios/`, so the viewer and Android gates run, and the backend gate runs the tests that read
client sources. Every gate must pass before merge. If more work is needed after that, the pull request
goes back to draft (`gh pr ready <number> --undo`) and is marked ready again when done.

[Tests and CI gates](../reference/ci-gates.md) lists every gate and what it checks.

## What you did

You made one user-visible change on three clients, checked that the copies match, ran the tests
that cover help content, confirmed the offline viewer did not need rebuilding, and opened a draft
pull request in the form the project expects.

Next:

- [Ship a feature on every client](../how-to/contributing/ship-a-feature-on-every-client.md), the
  checklist for larger changes
- [Change shared client logic (twins)](../how-to/contributing/change-shared-client-logic.md), for
  calculations and formatters that exist on every client
- [Cross-platform parity and shared logic](../explanation/design/cross-platform-parity.md), for the
  reasons behind the rules
