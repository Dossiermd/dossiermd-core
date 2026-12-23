---
title: "ADR-0003: The family is the unit of tenancy and encryption"
sidebar_label: "0003: Family as tenancy boundary"
sidebar_position: 3
sidebar_custom_props:
  area: "Platform and architecture"
description: "Why the family is the boundary for access, tenancy and encryption, and one login belongs to one family."
---

# ADR-0003: The family is the unit of tenancy and encryption

- **Status:** Accepted
- **Date:** 2026-06-29
- **Deciders:** Project maintainers

## Context

DossierMD tracks health records for households: a parent recording a child's vaccinations,
spouses sharing one set of records, an adult tracking a parent's medication. Many of the
people tracked never log in. The product also needs hereditary information to travel between
separate households with consent, and it had to work for one person tracking only themselves.

Any multi-tenant system has to decide what the tenant is. Here the answer also decides which
key encrypts a row, because encryption is per tenant
([ADR-0004](/adr/0004-per-family-envelope-encryption)). The first commit's
`app/models/family.py` states the choice in its docstring: "A *family unit* is the unit of
tenancy and the unit of encryption — each has its own data-encryption key. A single user is
just a family unit of one."

## Options considered

### The person (or the login) as the tenant

Each user owns their own data, and sharing is always an explicit grant between users. This
matches personal health records, but it fits badly when most of the people tracked have no
login. A child's records would belong to one parent's account, and the other parent would
need a grant for every item.

### Tenant and key separate from the household

A tenant could hold several keys, or a household could span several tenants. That gives
flexibility, but every query and every decryption would need a second question answered:
which key encrypts this row, and who may see it?

### The family as tenant, key and household at once (chosen)

One `Family` row is the isolation boundary for access, owns exactly one data key, and is the
household users think about. "Which family is this row in?" answers both "who can see it?"
and "which key decrypts it?".

## Decision

We make the **family** (called a "unit" in older code) the single boundary for tenancy and
encryption:

- **Family-owned rows carry a `family_id`** (a few child rows inherit it from their parent
  row). Family-scoped endpoints take the family from the path: data under
  `/families/{family_id}/…`, and family management (renaming, invitations, the recovery
  phrase) under `/units/{family_id}/…`. Access is checked against that path parameter:
  `require_family_access` for reads, `require_family_member` for writes (a `viewer` is
  read-only), `require_family_admin` for destructive and family-level actions.
- **Roles belong to the membership.** A `Membership` links a login `User` to a family with a
  role: `owner`, `admin`, `member` or `viewer`. Co-members share the family's key.
- **People and logins are separate.** A `FamilyMember` is a tracked person who may have no
  login. The member with `is_self` set is a login's own person record.
- **One person is a family of one.** Registration creates a personal family
  (`is_personal=True`) through `create_unit`, the single path for creating any family, so
  solo users and households run the same code.
- **Families never share keys.** When a record is shared with another family, by hand or
  automatically between connected families, the server writes a separate copy encrypted under
  a fresh per-share content key, and wraps that key under each family's own DEK. The
  recipient never touches the owner's DEK.

## Consequences

- **Tenancy is cryptographic as well as a policy check.** Ciphertext is bound to its family
  through the GCM associated data ([ADR-0007](/adr/0007-aes-gcm-with-context-binding)), so a
  blob copied into another family's row fails to decrypt even if an access check were missed.
- **Every member-scoped query must check the path family.** A request could otherwise name
  another family's `member_id` in its body. Code resolves people through `get_member`, which
  requires the person to belong to the addressed family, and a test sweep posts one family's
  member ids under another family's path across the member-scoped write endpoints.
- **Sharing costs a re-encryption.** Because keys are never shared, cross-family features
  (connections, record sharing) copy and re-encrypt data rather than granting access to the
  original. That
  keeps the boundary simple at the price of copies that must be refreshed or revoked.
- **One login, one family.** The design notes record that an earlier model allowed
  membership in several families and was reversed. An existing account cannot accept an
  invitation into a second family, and must use a separate login. The family model page
  explains why
  ([Families, people and logins](../explanation/design/family-model.md)).
- **Leaving a family means a new family.** A person who moves out gets a fresh family with
  its own key ([ADR-0024](/adr/0024-leaving-a-family-with-a-copy)).
- **Revisit if** a use case needs one login with simultaneous full access to two families
  with different keys. The current model gives that up on purpose.

## Where it lives

- [`app/models/family.py`](gh:app/models/family.py): `Family`, `Membership`, `Role`,
  `FamilyMember`, `Invitation`
- [`app/deps.py`](gh:app/deps.py#require_family_access): `require_family_access`,
  `require_family_member`, `require_family_admin`
- [`app/services/members.py`](gh:app/services/members.py#get_member): `get_member`, scoped to the
  path family
- [`app/services/units.py`](gh:app/services/units.py#create_unit): `create_unit`
- [`app/services/invitations.py`](gh:app/services/invitations.py): the one-family rule on
  acceptance
- [`tests/test_cross_tenant_member.py`](gh:tests/test_cross_tenant_member.py),
  [`tests/test_roles.py`](gh:tests/test_roles.py) and
  [`tests/test_viewer_permissions.py`](gh:tests/test_viewer_permissions.py)
