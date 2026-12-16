---
title: "ADR-0024: A person can leave a family with a copy of their record, and chooses what stays"
sidebar_label: "0024: Leaving a family with a copy"
sidebar_position: 24
sidebar_custom_props:
  area: "Backup, export and erasure"
description: "Why a person can leave a family with a re-encrypted copy of their record, and how they choose what the old family keeps."
---

# ADR-0024: A person can leave a family with a copy of their record, and chooses what stays

- **Status:** Accepted
- **Date:** 2026-07-06
- **Deciders:** Project maintainers

## Context

The family is the unit of tenancy and encryption: one family, one data key
([ADR-0003](/adr/0003-family-as-the-tenancy-boundary)). A person's record lives inside
the family that created it. That fits a household, but households change. A child grows up
and wants their own account. A couple separates. An adult who was added by a relative wants
to take their history with them.

A family key can't be shared with someone who has left, and a person's rows can't be
moved, because every ciphertext is bound by its associated data to its family
([ADR-0007](/adr/0007-aes-gcm-with-context-binding)). And the people who stay have a
legitimate interest too. A child's growth chart or a parent's diagnoses are part of the
family's own history, and hereditary conditions matter to the relatives left behind.

Move-out first landed on 2026-07-06: a claimed member could leave with
their own data, and the old family always kept a full copy. On 2026-07-30 two changes
followed. Retention modes let the person choose what the old family
keeps, because "always leave a full copy" was wrong for an estranged or divorce case.
Graduation invites let a person who never had a login go straight to
their own account.

## Options considered

### No leaving; only deletion

Simple. A person who leaves loses their history, or must ask the family to delete it. This
contradicts the project's rule that backup and export are first-class
([ADR-0013](/adr/0013-backup-and-export-are-first-class)).

### Export, and let the person import it elsewhere by hand

Uses existing tools, but depends on the person finding a separate import feature, and a
failure half-way could leave them in two places or none.

### A server-side handoff that copies, re-encrypts and detaches in one step

The server builds the person's slice, creates their new family, imports it under the new
key, and only then removes them from the old one. The person chooses what the old family
keeps.

## Decision

We let a person leave a family with a copy of their record, as one server-side handoff.

- **The copy.** `move_out_member` builds a portable archive of that one person's slice,
  creates a fresh personal family for their login, imports the slice there re-encrypted
  under the new family's key, and detaches their login from the old family **last**, all in
  one transaction. A failure never leaves the login in two families. The archive-import gate
  (`DM_ARCHIVE_IMPORT_ENABLED`, off by default) does not apply, because the server built the
  archive itself.
- **The person stays in the old tree.** The old family keeps the same `FamilyMember` row,
  now managed (no login), so relationships and identity survive the split.
- **What stays is a choice.** On move-out the retention mode is `full_copy` (the default,
  so older clients keep their behaviour), `placeholder` (the person, photo and relationships
  only) or `placeholder_hereditary` (the placeholder plus records flagged hereditary, so
  relatives' risk views stay accurate). Leaving a shared family (`POST
  /families/{id}/leave`) offers `everything`, `placeholder`, `placeholder_hereditary` or
  `nothing`, with an optional copy.
- **Purges are asynchronous.** Any removal from the old family is queued on the erasure
  engine in the same transaction ([ADR-0039](/adr/0039-asynchronous-erasure-engine)), which
  records the choice in its off-database ledger.
- **Reconnection is opt-in.** The handoff can propose a connection and person link between
  the two families; the other family must accept before anything is shared again.
- **Graduation** is the same machinery for a managed person without a login: an invitation
  of kind `graduation`, accepted through `POST /auth/register-and-graduate`, creates the
  login and runs the move-out in one step.

## Consequences

- A person's record can outlive their membership of a household, and the household can
  keep what it legitimately needs. The choice is the leaver's, and the copy is real
  ciphertext under their own key.
- Every new member-scoped domain must ride the per-member archive and be handled by the
  retention sweep. Drift tests fail when a new model is neither covered nor excluded, so
  this is enforced, but it is one more thing a feature has to do.
- The handoff is a heavy transaction: it builds, imports and re-encrypts a whole person.
  Large records take time, and the step holds locks while it runs.
- `full_copy` means two families hold the same history. That is the default because it
  loses nothing, but it is a privacy cost the leaver should understand; the clients explain
  each choice.
- Leaving needs a fresh password, and a passkey where the account uses one.
- **Revisit if** families need to transfer a person without a copy staying anywhere at the
  moment of handoff. Today the old family's purge runs after the copy, asynchronously.

## Where it lives

- [app/services/moveout.py](gh:app/services/moveout.py): `move_out_member`
- [app/api/units.py](gh:app/api/units.py): move-out and graduation-invite routes
- [app/api/erasure.py](gh:app/api/erasure.py): `POST /families/{family_id}/leave`
- [app/services/erasure/sweep.py](gh:app/services/erasure/sweep.py): the retention sweep
- [web/src/components/RetentionChooser.tsx](gh:web/src/components/RetentionChooser.tsx):
  the web choice, twinned on Android and iOS
- [tests/test_scaling_moveout.py](gh:tests/test_scaling_moveout.py),
  [tests/test_graduation.py](gh:tests/test_graduation.py) and
  [tests/test_leave_family.py](gh:tests/test_leave_family.py)
- [Families, people and logins](../explanation/design/family-model.md)
