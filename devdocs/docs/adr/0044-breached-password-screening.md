---
title: "ADR-0044: New passwords are screened against a pinned list of breached passwords"
sidebar_label: "0044: Breached-password screening"
sidebar_position: 44
sidebar_custom_props:
  area: "Accounts and access"
description: Why new passwords are checked against a breached-password list committed to the repository, with an online lookup only as an opt-in extra.
---

# ADR-0044: New passwords are screened against a pinned list of breached passwords

- **Status:** Accepted
- **Date:** 2026-10-18
- **Deciders:** Project maintainers

## Context

Before October 2026 the only rule on a new patient password was a minimum length of
12 characters. A 12-character password can still be one of the most common passwords in
circulation ("password1234", a keyboard walk, the product's own name with a year). Those are
the first guesses in any credential-stuffing or online guessing attack, and account sign-in is
the door to a family's medical records.

Current guidance (for example NIST SP 800-63B) is to check new passwords against values known
to be compromised and against context such as the user's own name, rather than to impose
composition rules.

Two constraints shaped how to check:

- [ADR-0035](/adr/0035-no-third-party-requests-from-apps) and
  [ADR-0018](/adr/0018-ai-runs-inside-the-deployment) keep data inside the deployment by default.
  A lookup service such as Have I Been Pwned's range API sends a hash prefix out of the
  deployment on every password change. That is a small disclosure, but it is a third-party
  request made because a person is changing their password.
- The check has to work offline, in tests, and on a self-hosted install with no outbound
  network.

## Options considered

### Online lookup only

Query the Pwned Passwords range API (k-anonymity: only the first five hex characters of a SHA-1
hash leave). It covers far more passwords than any local list. It needs outbound network, adds
a dependency on a third party's availability, and makes a request per password change.

### A local list fetched at build or start-up

Download a list when building the image. The bytes would change without review, and an
offline build would fail or ship without the check.

### A local list committed to the repository, verified on load

Package a fixed list of hashes with a manifest that records its source revision, checksums,
licence and normalisation. Verify it strictly every time it loads. Offer the online lookup as
an opt-in extra for self-hosters.

## Decision

We screen every new patient password against a pinned local corpus, with an optional online
lookup that only a self-hoster can turn on.

- The corpus is the UK NCSC's list of the 100,000 most-used passwords (derived from Have I Been
  Pwned data), taken from a pinned revision of the SecLists repository. It is stored as sorted,
  unique SHA-256 hashes of each entry after NFKC normalisation and case folding, beside a
  manifest and the source licence. `scripts/build_password_corpus.py` rebuilds it from a
  reviewed local copy and never fetches.
- [`load_password_corpus`](gh:app/security/password_policy.py#load_password_corpus) checks the manifest's
  schema and policy version, the SHA-256 of the hash file and of the licence, the byte size,
  the entry count, and that every row is a lowercase hash in strictly increasing order. Any
  mismatch is a start-up failure, in every environment.
- [`validate_new_password`](gh:app/security/password_policy.py#validate_new_password) refuses a password that is
  outside 12–256 characters (or over 1,024 UTF-8 bytes), that matches the corpus with or
  without surrounding whitespace, or that is built only from words taken from the person's
  email address and display name (or "DossierMD") plus digits and punctuation.
- [`screen_new_password`](gh:app/services/password_screening.py#screen_new_password) is the one refusal
  boundary every patient credential writer calls: sign-up, invitation sign-up, password
  change, password reset and account recovery. Refusals are a `422` with a fixed code and plain guidance, never an echo of the
  password.
- `DM_PASSWORD_HIBP_ENABLED` (default false) adds the Pwned Passwords range lookup on a
  self-hosted install. It has a two-second deadline and a fixed origin, and an unavailable
  service is counted, not treated as a refusal. A hosted deployment refuses to start with it on.

## Consequences

- The most common passwords are refused on every install with no network dependency, and the
  check behaves the same in tests as in production.
- The list is deliberately small. Passwords that are breached but not among the 100,000 most
  common pass the local check; the online lookup is the way to cover them, for self-hosters who
  accept the outbound request.
- Changing the corpus is a reviewed change to committed files, and bumping the policy version
  is part of it.
- Existing passwords are not re-checked. The rule applies when a password is set.
- The corpus's licence and attribution travel with it in `app/security/data/`.

## Where it lives

- [`app/security/password_policy.py`](gh:app/security/password_policy.py): corpus loading and the local policy
- [`app/security/data/`](gh:app/security/data/): the hash file, its manifest and licence
- [`app/services/password_screening.py`](gh:app/services/password_screening.py): the refusal boundary
- [`app/services/password_hibp.py`](gh:app/services/password_hibp.py): the optional range lookup
- [`scripts/build_password_corpus.py`](gh:scripts/build_password_corpus.py)
- [`tests/test_password_corpus.py`](gh:tests/test_password_corpus.py), [`tests/test_password_policy.py`](gh:tests/test_password_policy.py), [`tests/test_password_screening.py`](gh:tests/test_password_screening.py)
