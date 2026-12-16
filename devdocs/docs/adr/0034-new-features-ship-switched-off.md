---
title: "ADR-0034: Unready and higher-risk features ship switched off, and off is real on every install"
sidebar_label: "0034: Features ship switched off"
sidebar_position: 34
sidebar_custom_props:
  area: "Operations and hardening"
description: Why features that are not ready, or that open new ways in or out, ship switched off, and why off is enforced on every install.
---

# ADR-0034: Unready and higher-risk features ship switched off, and off is real on every install

- **Status:** Accepted
- **Date:** 2026-08-24
- **Deciders:** Project maintainers

## Context

Operator feature flags gate every optional page
([ADR-0015](/adr/0015-operator-feature-flags)). In their first form, a feature with no flag
row was treated as on by every client, so adding the flag system hid nothing until an
operator created a row. The registered default in `KNOWN_FLAGS` was only used when an
operator opened the console's flags page, which created the missing rows.

By August 2026 six features were built but not ready for launch: Year in review, Genetics,
Insurance, Screening, Travel health and Treatments. Changing their default to off would have
done nothing on a fresh install, because there were no rows. Worse, the first time an
operator opened the flags page, the rows would have been created with the new default and
the features would have vanished from under people already using them.

A change on 2026-08-24 fixed this for those six and set the pattern. Later
features with a new ingress or egress path followed it: Email in, the hub builder, the AI
assistant connector, and record explanations ship with their flags off.

## Options considered

### Change the registered default only

One line per feature. Inert on existing installs and retroactively disruptive later, as
described above.

### Remove unready features from the build

Nothing to switch. Code that is finished but held back would have to live on a branch and
drift.

### Default off, and make the default take effect everywhere

Ship the code, keep it off, and make sure "off" is what every install resolves,
on the server and in every client.

## Decision

We ship a feature switched off when it is not ready for launch, or when it opens a new path
for data to enter or leave (forwarded email, an assistant connector, an external model).
Off has to be real:

- **The default is registered** as `False` in `KNOWN_FLAGS` (or the integration registry's
  `offer_default`).
- **The default is effective without a row.** The resolver now builds the flag map from
  every registered default and overlays stored rows, so an install that never opened the
  flags page gets the default. When the six launch flags were switched off, migration
  `0143_seed_launch_flags` also upserted their rows as off on every instance and reset
  stale targeting, so existing installs changed together.
- **Clients fail closed.** A key that is missing from the resolved map counts as off on web,
  Android and iOS (`operatorFlagValue`), and nothing gates on until the map has loaded.
- **The server agrees.** Gated endpoints use `require_flag` and answer 404 when the feature
  is off. Mobile route guards stop a restored back stack or a stale link from opening a
  switched-off screen.
- **Some features also need configuration** before they can be on at all: Email in needs
  `DM_INBOUND_ADDRESS_DOMAIN`, archive import needs `DM_ARCHIVE_IMPORT_ENABLED`, and each
  integration needs its own credentials. Until then the resolver reports the flag off
  regardless of its row.

An operator turns a feature on from the console, for everyone or for chosen users,
families or countries.

## Consequences

- A fresh install exposes only what is ready, and a risky ingress or egress path is never on
  by accident.
- Changing a default is no longer a one-line change for features that already have rows. A
  migration that changes stored rows must accompany it, and the default and the migration
  change together.
- Failing closed means a failed flag fetch hides optional pages until it succeeds. That is
  the safer error; the clients retry.
- Help articles and links into a switched-off feature have to be filtered, or people are
  sent to pages that don't exist. The help centre asks the host whether a route is enabled.
- Operators of existing installs saw six pages disappear on upgrade. That was intended, and
  each can be switched back on.
- **Revisit if** a flag needs to default on for new installs but stay as-is on old ones. The
  current mechanism can't express that without a migration.

## Where it lives

- [app/services/feature_flags.py](gh:app/services/feature_flags.py): `KNOWN_FLAGS`,
  `registered_flag_defaults`, `resolve_target_flags`
- [`migrations/versions/0001_core_baseline.py`](gh:migrations/versions/0001_core_baseline.py):
  the launch-flag seed (migration 0143 is squashed into the core baseline)
- [app/services/integration_registry.py](gh:app/services/integration_registry.py):
  `offer_default` per integration
- [web/src/lib/featureFlags.tsx](gh:web/src/lib/featureFlags.tsx): `operatorFlagValue` and
  `RequireFlag`
- [tests/test_launch_flags.py](gh:tests/test_launch_flags.py) and
  [tests/test_flag_display_defaults.py](gh:tests/test_flag_display_defaults.py)
