---
title: "Work on DossierMD as an AI agent"
sidebar_label: "Work as an AI agent"
sidebar_position: 9
description: "Which guidance files to read, the binding rules agents most often break, and how to verify a change before you report it done."
---

# Work on DossierMD as an AI agent

This guide is for AI coding agents and for the people who run them. The repository carries
guidance written for agents; this page says which file covers what, lists the rules that agents
break most often, and gives the checks to run before an agent reports a change as done. The rules
bind human contributors too.

## Which file to read

| File | What it holds | Read it when |
| --- | --- | --- |
| [CLAUDE.md](gh:CLAUDE.md) (root) | Repository-wide binding rules: parity, the rule for shared logic twins, the API contract chain, client conventions (axis labels, accessibility, dates), the security invariants, all commands | Always, first |
| [AGENTS.md](gh:AGENTS.md) (root) | An older, shorter copy of the root rules, for tools that read that file name | Your tool reads `AGENTS.md`. Where it differs from `CLAUDE.md`, follow `CLAUDE.md` |
| `app/CLAUDE.md` | The backend conventions, migrations, the encryption flow and the index of the subject guides | You change the backend, or need to find a guide |
| `app/guide/` | One file per subject, with each feature's models, endpoints and client components. Not loaded automatically | Before feature work on any client, read the guide for that subject |
| [shared/TWINS.md](gh:shared/TWINS.md) | The rules of every shared logic twin. Not loaded automatically | Before you change client logic, search it for the file or function |
| `web/`, `android/`, `ios/`, `admin/`, `shared/`, `viewer/`, `integrations/` `CLAUDE.md` | Folder-scoped conventions, loaded automatically by Claude Code when you work under the folder | You change files in that folder |
| [Design principles](../../explanation/design/design-principles.md) | The two binding principles: progressive disclosure over one shared core, and "backup and export are first-class" | Before any design decision |
| [SECURITY.md](gh:SECURITY.md) | The encryption model in detail | Before you change `app/security/`, `app/rag/`, `app/backup/` or `app/export/` |
| [ios/PORTING.md](gh:ios/PORTING.md) | Naming parity between Kotlin and Swift | Before you change Swift code |
| The feature request issue template | How to file deferred work, cut corners and known limits as issues | Before you assume something is missing by accident (search the open issues), and whenever you leave a gap |
| [devdocs/STYLE.md](gh:devdocs/STYLE.md) | The style and public-safety rules for this site | Before you write a docs page |

The per-folder files are dense and written for agents. Use them to find the code, then read the
code: the code is the source of truth, and a guidance file can be out of date.

## Rules agents most often break

### Parity across clients

A patient-facing change on one client is not done until web, Android and iOS have the same
change, in the same pull request. If you cannot make one of them, file an issue
for the gap. A change only to `web/` that adds a patient feature is incomplete. The
operator console and the marketing site are exempt. See
[Ship a feature on every client](ship-a-feature-on-every-client.md).

### Shared logic twins

Before you edit a calculation, formatter, label map or user-facing string on a client, search for
its counterparts (`git grep "↔"` and the twin list in `shared/TWINS.md`) and change all of
them. Copy numbers and strings exactly. When one agent edits the Android half and another the iOS
half in parallel, the two halves drift; give both halves of a twin to one agent. See
[Change shared client logic](change-shared-client-logic.md).

### The API contract chain

After any change to an endpoint or a request or response model, regenerate `openapi.json` and the web
types, and update the hand-written Android and iOS DTOs.
The web and admin type check runs only after merge, so a skipped step is not caught in review.
See [Change an API endpoint or model](change-the-api.md).

### The committed viewer dist

An edit under `viewer/`, `web/src/lib/` or `shared/src/` can change the committed bundle in
`app/export/viewer_assets/`. Run `npm run build:viewer` and commit whatever changed. Never edit
or hand-merge the bundle. See [Rebuild the offline viewer](rebuild-the-offline-viewer.md).

### Security invariants

These hold on every change. Do not weaken one to make a test pass or a feature simpler; if a task
seems to need that, stop and ask the person you are working for.

1. Tier 2 holds on every egress. Any new export, share, report or agent path filters out
   records marked `exclude_from_processing`.
2. Member-scoped resources check the path `family_id`. Never load a record by a
   caller-supplied member or resource id alone.
3. Capability tokens are stored hashed. Return the raw token once, at creation.
4. Public, unauthenticated responses send `cache-control: no-store`, serve inline only a
   safe list of types, and never trust an uploaded file's declared type for active content.
5. Server-side fetches of a user's or operator's URL go through
   [`validate_public_url`](gh:app/services/net_guard.py#validate_public_url) with redirects turned off.
6. Changes to authentication state increment `User.token_version`.
7. Never log secrets or health data.

Plaintext of encrypted fields comes only from
[`open_family_cipher`](gh:app/security/boundary.py#open_family_cipher). Never unwrap a family key directly. The
reasoning is in [Security and privacy design](../../explanation/security/index.md).

### Tests for every fix

Every bug fix comes with a regression test that fails before the fix and passes after it, where a
test is possible. State in your report which test pins the fix.

### Supply chain

- Pin every GitHub Action to a full commit SHA with the version in a comment
  (`uses: actions/checkout@<40-hex-sha> # v7.0.1`), and every container image to a digest
  (`image@sha256:…`). A tag can be moved to different code; a SHA cannot.
- Never edit the Python lock files (`uv.lock`) by hand. Change a `pyproject.toml` and run
  `python scripts/lock_python.py`.

See [ADR-0019](/adr/0019-hash-locked-dependencies-and-pinned-actions).

### Migrations

Every schema change has a migration. Migrations are idempotent, have ids of 32 characters or
fewer, and keep the chain linear. Autogenerated drafts always need rewriting. See
[Write a database migration](write-a-migration.md).

### Deferred work and the scope

- When you cut a corner, stub something or defer part of a task, file an issue that
  follows the feature request issue template instead of a `# TODO` in the code.
- Change only what the task needs. Do not reformat or refactor nearby code. If you see unrelated
  dead code, mention it; do not delete it.
- Write an ADR for a decision that is expensive to reverse or that departs from a rule in
  `CLAUDE.md` ([Architecture decision records](/adr)).
- If a change alters something a page on this site describes, update the page.

### Pull requests

Open pull requests as drafts (`gh pr create --draft`). The pre-merge gates skip drafts, so review
rounds and fixes happen in the draft, checked with local runs. Mark the pull request ready
(`gh pr ready <number>`) only for the final checks; that run must pass before merge. Until then
`CI passed` reads failed, so a draft can never satisfy the required check.

## Verify before you report done

An agent's report is only as good as the commands behind it. Before you say a change is done:

1. Run the checks for every area you touched ([Run the tests](run-the-tests.md) has the table).
   Run the specific files first, then the suite.
2. Check generated and committed artefacts:

   ```bash
   git status --short
   ```

   Look for an `openapi.json`, `api.gen.ts` or viewer dist that should have
   changed and did not, or changed and is not staged.
3. Read the diff of every file you changed. Confirm that each changed line traces to the task.
4. If you changed docs, run `npm run check:links` in `devdocs/`.
5. Report exactly what you ran and the result. Name what you could not run, such as iOS tests
   without a Mac, and the gaps you filed as issues. Do not report a test as
   passing unless you saw it pass.

## Working with several agents

- Give each agent its own set of files. Two agents that edit the same file overwrite each other.
- Let only one agent run git commands that change state. A `git stash`, `checkout` or `reset`
  run by one agent can discard another agent's uncommitted work in the same checkout.
- Freeze shared contracts (DTO shapes, file lists, names) before parallel work starts, so that
  agents do not each invent a different version.
