---
title: "ADR-0015: Operator feature flags, composed with per-user hiding"
sidebar_label: "0015: Feature flags and per-user hiding"
sidebar_position: 15
sidebar_custom_props:
  area: "Operations and hardening"
description: "Why operator feature flags are enforced on the server and combined with a per-user menu preference on the clients."
---

# ADR-0015: Operator feature flags, composed with per-user hiding

- **Status:** Accepted
- **Date:** 2026-06-29
- **Deciders:** Project maintainers

## Context

DossierMD covers a lot of ground: measurements, labs, documents, medications, sleep,
nutrition, exercise, cycle tracking, pregnancy, family history, sharing and more. Two
different people want to turn parts of it off, for different reasons.

- **The operator** wants to control what the installation offers: hold back a feature that
  isn't ready, try one with a few families first, or keep one away from a region. This is a
  decision about the product, and it has to hold on the server, not only in the menus.
- **The patient** wants a shorter menu. Someone who only tracks blood pressure does not
  want twenty entries in the navigation. This is a personal preference about their own
  view, and it must never make their data unreachable.

The first commit already had operator flags: a `feature_flags` table, allow and deny
targeting, and a `GET /feature-flags` map for the clients. Per-user hiding arrived on
2026-07-04, as `User.hidden_features` and the Settings → Menu
features screen.

## Options considered

### Configuration in environment variables

Simple, and fits the self-hoster layer. But a change needs a restart, it can't target one
family or one country, and the clients would still need to be told the result.

### One mechanism for both operator and patient

Store the patient's choice as a per-user flag override. This mixes the two meanings: a
patient's "hide" would become an operator-level "off", and the server would start refusing
the patient's own data.

### Operator flags on the server, and a separate per-user hide list on the clients

Two mechanisms with one clear rule for combining them.

## Decision

We keep two independent switches and compose them on every client.

**Operator flags** live in the `feature_flags` table. Each flag has a `default_enabled`
baseline and `rules` with `allow` and `deny` targets by user id, family id and country.
`evaluate_flag` resolves one flag in a fixed order: a `deny` match is off; otherwise, if
any `allow` targets are set, the flag is on only for a match; otherwise it follows
`default_enabled`. Country targeting uses the patient's self-declared `User.country`, never
IP geolocation. The curated registry of switchable features is `KNOWN_FLAGS` in
`app/services/feature_flags.py`. Operators edit flags on the console's Feature flags page
([ADR-0014](/adr/0014-separate-operator-console-and-realm)).

The server enforces them. `GET /feature-flags` returns the resolved map for the caller and
the current family, and `require_flag("key")` makes an endpoint answer 404 when its feature
is off, so a disabled feature looks absent rather than forbidden.

**Per-user hiding** is `User.hidden_features`, a list of keys set with `PATCH /me` and
synced across the person's devices. It is a display preference only. `require_flag`
ignores it, so the data and endpoints stay reachable.

Every client shows a feature only when the operator flag resolves on **and** the key is not
in `hidden_features`: web `useFeatureFlags` in `web/src/lib/featureFlags.tsx`, Android
`Session.flag` in `DossierMDRepository.kt`, and the iOS twin. The list of hideable pages is
a twin registry, `HIDEABLE_FEATURES`, on web, Android and iOS (`ios/DossierMD/App/Navigation.swift`),
and its keys must match the nav flag keys.

## Consequences

- One registry and one resolver decide every flag, on every surface. Hosted billing plans
  compose in as a further gate in the same resolver, without a second flag system.
- A patient can declutter freely, because hiding never deletes or blocks anything. When a
  hidden page is opened directly, the client names it and offers to show it again; when the
  operator has switched it off, the client returns home without comment.
- The two kinds of "off" must stay distinct in code and copy. That is a rule contributors
  have to learn.
- The original rule was that a feature with no flag row is on. That made it easy to ship
  features ungated, but it meant a changed default did nothing until a row existed.
  Today the server resolves a missing row from the registered default, and the clients
  treat a key missing from the map as off. [ADR-0034](/adr/0034-new-features-ship-switched-off)
  records why.
- Adding a gateable page touches the flag registry, the nav groups on each client and the
  hideable-feature twins. The offline viewer's coverage gate also checks each flag key
  ([ADR-0033](/adr/0033-offline-viewer-in-every-archive)).
- **Revisit if** operators need gradual percentage rollouts or experiments. The rules model
  only supports explicit targets today.

## Where it lives

- [app/services/feature_flags.py](gh:app/services/feature_flags.py): `KNOWN_FLAGS`,
  `evaluate_flag`, `resolve_target_flags`
- [app/models/feature_flag.py](gh:app/models/feature_flag.py): the flag row and its rules
- [app/deps.py](gh:app/deps.py): `require_flag`
- [app/models/user.py](gh:app/models/user.py): `hidden_features`
- [web/src/lib/featureFlags.tsx](gh:web/src/lib/featureFlags.tsx) and
  [web/src/lib/features.ts](gh:web/src/lib/features.ts): web composition and
  `HIDEABLE_FEATURES`
- [android/app/src/main/java/com/dossiermd/data/DossierMDRepository.kt](gh:android/app/src/main/java/com/dossiermd/data/DossierMDRepository.kt):
  Android `Session.flag`
- [admin/src/pages/FeatureFlagsPage.tsx](gh:admin/src/pages/FeatureFlagsPage.tsx): the
  operator editor
- [tests/test_flag_country_targeting.py](gh:tests/test_flag_country_targeting.py)
