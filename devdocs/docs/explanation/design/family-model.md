---
title: "Families, people and logins"
sidebar_label: "Family model"
sidebar_position: 3
description: "How DossierMD models families, the people in them, the logins that manage them, roles, the family tree, and leaving a family."
---

# Families, people and logins

Everything in DossierMD belongs to a **family**. This page explains what a family is, how the
people in it differ from the logins that manage it, what each role can do, how the family tree
works, and what happens when someone leaves. It is for contributors working on anything that
touches people or access, and for readers who want to know who can see what.

In older code and in the API a family is often called a **unit** (`create_unit`, `POST /units`).
The two words mean the same thing. User-facing text says "family".

## A family is the tenant, the key and the household

A [`Family`](gh:app/models/family.py#Family) is three things at once, and we deliberately do not
split them:

1. the **tenant**, the boundary for data and access;
2. the **encryption boundary**, because each family owns exactly one data key; and
3. the **household** that people think in terms of.

Joining these makes the system easy to reason about. "Which key encrypts this?" and "who can see
this?" always have the same answer: whichever family it is in. Every encrypted field is bound to
its family through the ciphertext's associated data, so a blob moved to another family does not
decrypt. Tenancy is a cryptographic fact, not only a policy check. The decision is recorded in
[ADR-0003](/adr/0003-family-as-the-tenancy-boundary), and the key hierarchy in
[the encryption model](../security/encryption-model.md).

### A single person is a family of one

There is no separate "solo" account type. Registration makes a family with `is_personal=True`,
an owner membership, a person record for the new user, the family's keys and a one-time recovery phrase.
A person tracking only themselves and a six-person household run the same code; the solo case is
`n = 1`.

[`create_unit`](gh:app/services/units.py#create_unit) in `app/services/units.py` is the only path that
creates a family. Registration and `POST /units` both go through it. Keeping one path means
every family gets the same guarantees: a key, a recovery phrase, an owner and a default sharing
policy.

## The core entities

The diagram shows the tables at the centre of the model and how they relate.

```mermaid
erDiagram
  FAMILY ||--|| FAMILY_KEY : "owns"
  FAMILY ||--o{ MEMBERSHIP : "grants"
  USER ||--o{ MEMBERSHIP : "holds"
  FAMILY ||--o{ FAMILY_MEMBER : "tracks"
  USER |o--o{ FAMILY_MEMBER : "is"
  FAMILY ||--o{ MEMBER_RELATIONSHIP : "scopes"
  FAMILY_MEMBER ||--o{ MEMBER_RELATIONSHIP : "from or to"
  FAMILY ||--o{ INVITATION : "issues"
  FAMILY {
    uuid id
    string name
    bool is_personal
  }
  FAMILY_KEY {
    bytes wrapped_dek
    int key_version
    bytes recovery_wrapped_dek
  }
  MEMBERSHIP {
    uuid user_id
    uuid family_id
    enum role
    enum pending_role
  }
  FAMILY_MEMBER {
    uuid family_id
    uuid user_id
    bool is_self
    string display_name
  }
  MEMBER_RELATIONSHIP {
    enum relation_type
    bool half
    bool biological
  }
```

| Entity | Code | What it is |
| --- | --- | --- |
| Family | [`app/models/family.py`](gh:app/models/family.py#Family) | The tenant and encryption boundary. |
| Family key | [`app/models/family_key.py`](gh:app/models/family_key.py) | The family's keys. A zero-standing-key family stores its public keys and a copy of its data keys wrapped by the recovery phrase; each login's own wrapped copy is in `family_member_keys`. A legacy family stores its data key wrapped by the master key, plus a copy wrapped by the recovery phrase. |
| User | [`app/models/user.py`](gh:app/models/user.py) | A login: email, sign-in record (no password hash for an account that signs in with OPAQUE), account preferences. Holds account settings, not health records. |
| Membership | [`app/models/family.py`](gh:app/models/family.py#Membership) | Links a login to a family with a role. |
| Family member | [`app/models/family.py`](gh:app/models/family.py#FamilyMember) | A **person** whose health is tracked. May or may not have a login. |
| Relationship | [`app/models/relationship.py`](gh:app/models/relationship.py) | A parent, sibling or partner edge between two people in one family. |
| Invitation | [`app/models/family.py`](gh:app/models/family.py#Invitation) | An offer to join a family, optionally claiming a managed person, or a graduation offer to leave with a login of one's own. |

## People and logins are different things

The most important distinction in the model is between a **person** and a **login**.

A `FamilyMember` is a person whose health is recorded. A `User` is a login, with an email and a
password. They are separate tables because most people in a family tree will never log in: a
child, a grandparent, a relative who has died.

- A **managed person** is a `FamilyMember` with no `user_id`. Their records hang off them like
  anyone's, encrypted under the family key. You do not need anyone else to have an account to
  record that your father had early-onset Parkinson's.
- A **login person** has `user_id` set. The member that is the login's own record has
  `is_self=True`; it is that login's node in the family tree, and the person their "me" views
  start from.

A managed person can later be **claimed**. An invitation that names a `member_id` lets the
invitee attach their new login to that exact person, so a spouse you added by hand keeps the
history you already recorded for them.

### One account, one family

A login belongs to exactly one family. This is enforced when an invitation is accepted:
`apply_acceptance` in [`app/services/invitations.py`](gh:app/services/invitations.py) refuses an
existing account that already belongs to a different family, and tells the person to use a
separate login. A new person invited into a household registers and accepts in one step, and the
inviting family becomes their only family.

The `memberships` table could hold more than one row per user; the rule is enforced in the
service, not the schema. We considered allowing several families per login and decided against
it. The cases that seemed to need it are covered by the other mechanisms on this page:

- **Separated parents.** A child without a login is a managed person in each parent's family:
  two rows under two keys. The parents keep their own accounts and **connect** to share
  hereditary information.
- **Caring for an ageing parent.** The parent's records live in the parent's own family. A
  caregiver who needs full control uses that family's login.
- **A child growing up.** They **graduate** into a family of their own (see
  [Leaving a family](#leaving-a-family)).

What strict one-to-one gives up is one login with full access to two separately keyed
households at once. In exchange the model stays simple: your account is your family.

## Roles

Each membership has a role, and the roles form a strict ranking: owner > admin > member > viewer.
The ranking is in [`app/deps.py`](gh:app/deps.py#_ROLE_RANK). Three dependencies in the same file
apply it to endpoints: `require_family_access` (any role, for reads), `require_family_member`
(member and above, for writes) and `require_family_admin` (owner or admin).

| Role | Read | Add and edit records and people | Remove people, invite logins, manage connections | Change memberships |
| --- | --- | --- | --- | --- |
| Viewer | Yes | No | No | No |
| Member | Yes | Yes | No | No |
| Admin | Yes | Yes | Yes | Members and viewers only; a raise to admin waits for an owner to confirm |
| Owner | Yes | Yes | Yes | Anyone, including granting ownership |

Erasing the whole family is owner-only.

The rule for who may change a membership is one function,
[`can_manage_membership`](gh:app/services/units.py#can_manage_membership): an owner can manage anyone, and an
admin can manage only members and viewers. Only an owner can grant ownership, and a family must
keep at least one owner.

Raising someone to admin or owner always needs an owner and a verified email address. An
invitation to join as an owner or admin starts as a viewer with a `pending_role`; an owner
confirms the role once the invitee's email is trusted, or declines it, which leaves view-only
access. An owner can raise an existing login directly once that login's email is verified. An
admin who raises someone to admin records only a pending role, for an owner to confirm. Viewers are read-only on every client, and
the clients hide or disable write controls for them through one shared gate per client.

:::note
Roles control the family's shared records. A person's daily journal has its own rule: it is
private to its author by default, and even the family's owner cannot read it through the apps
unless the author shares it with the family. In a legacy family this is an access rule, not separate encryption: the journal is encrypted
under the family key like everything else, so anyone who restores a family backup with the
recovery phrase can read it. In a zero-standing-key family the written text of a claimed
person's entry is encrypted by their own app under a key the server never holds
([data tiers](../security/data-tiers.md)).
:::

## Three ways people relate to a family's data

There are exactly three ways a person can relate to a family's data. They differ on two
questions: does the person have a login, and do they share the family's key?

| Mechanism | Has a login? | Shares the key? | Models |
| --- | --- | --- | --- |
| Managed person | No | Lives inside the key | A relative you track who does not log in |
| Co-membership | Yes | Yes, the same key | A second adult who runs the same household, such as a spouse |
| Connection | Yes, in a separate family | No | A separate household you exchange hereditary information with, such as your parents |

**Co-membership** is several `Membership` rows on one family. Co-members share one truth and one
key, so there is no per-record sharing between them.

A **connection** links two separate families with two-sided, revocable consent
([`UnitConnection`](gh:app/models/connection.py)). Connected families never share keys. On top
of an accepted connection:

- A **member link** ([`MemberLink`](gh:app/models/member_link.py)) is a two-sided assertion that
  "the Mum I track" is "the `is_self` person in my mother's family". It lets two family trees
  join into one logical tree without either side handing over a key. The offering family's person
  is named to the other family by a copy of that one name, sealed to its public key
  ([ADR-0089](/adr/0089-linked-names-sealed-for-the-other-family)). The other family says which of
  its own people that is.
- A **shared record** ([`SharedRecord`](gh:app/models/share.py)) is encrypted under a fresh
  content key, and that content key is wrapped twice: once under the owner's family key and once
  under the recipient's. The recipient reads it with their own key. Revoking the share removes the
  recipient's wrapped copy, and the ciphertext becomes unreadable to them.

The diagram shows two families joined by a connection, with one person linked across it.

```mermaid
flowchart LR
  subgraph yours["Your family: key A"]
    you["You (is_self)"]
    mum["Mum (managed)"]
  end
  subgraph theirs["Parents' family: key B"]
    mumself["Mum (is_self)"]
    dad["Dad"]
  end
  yours <-->|"connection"| theirs
  mum -.-|"member link"| mumself
```

Identity is federated. There is no global table of people. Your brother is a managed person in
your family and the `is_self` person in his own, as two rows under two keys. A global person
table would be a cross-tenant join target, which is exactly what per-family keys exist to avoid.
"Same person" is an assertion between two families, made by consent.

The details of sharing, invitations and links are in
[Sharing, invitations and capability links](../security/sharing-and-links.md).

## The family tree

Relationships between people in one family are `MemberRelationship` edges. There are three
types, in [`RelationType`](gh:app/models/relationship.py#RelationType): `parent` (directed),
`sibling` and `partner` (both symmetric). A child edge is never stored; it is the inverse of a
parent edge. Two flags refine an edge:

- `half` marks a half-sibling. It still counts as a first-degree relative, but adding one does
  not copy the other sibling's parents onto them. The half-sibling's other parent is not your
  blood relative, so relatedness never continues through them.
- `biological=False` marks an adoptive or step relationship. It is drawn in the tree, but it is
  excluded from relatedness: no heritable condition travels along it.

When you add a full sibling, the server adds the implied parent edges so both siblings sit under
the same parents (`shared_parent_edges`). A parent you add to one child is also offered to the
child's siblings, but never to a recorded half-sibling or to someone who already has two blood
parents. An import copies parents only between people recorded as full siblings: children who share
one parent may be half-siblings, so it leaves them as the file has them. The server refuses a
relationship that would make someone their own ancestor, or that would make two people both blood
siblings and blood ancestor and descendant (`EdgeGuard`). An import leaves such a relationship out
and reports how many it skipped. When you add a relationship yourself, the server also refuses one
that makes people linked as full siblings disagree, over their blood parents or a half-sibling
link, and says how to record a half-sibling instead (`splits_full_siblings`). These functions are in
[`app/services/tree.py`](gh:app/services/tree.py).

### Blood relatives and kinship are different walks

The tree answers two different questions, and they use different edges.

**Degree of relatedness** decides hereditary reach: which relatives a condition is relevant to.
[`compute_tree`](gh:app/services/tree.py#compute_tree) walks only genetic edges (biological parent and
sibling). It is a breadth-first search over states of (person, still ascending). From a person
you may step up to a parent only while ascending, sideways to a full sibling, and down to a child,
which ends ascending. That rule stops a path from going down to a shared child and back up to
the other parent, which is how the walk keeps spouses and in-laws out of the blood relatives. A
half sibling (marked `half`, or sharing only one recorded parent) is a shortcut for "up to the
shared parent, then down": the walk takes it only while ascending, and it ends ascending, so a
half-sibling's other parent and that parent's family are never counted. A
condition in you reaches your children, parents and siblings, but not your spouse's family. The default
reach is four degrees (`DEFAULT_MAX_DEGREE`). The blended-family cases in
[`blended_family_degrees_v1.json`](gh:tests/fixtures/blended_family_degrees_v1.json) pin the
degrees for both the server and the offline viewer.

**Kinship naming** decides what to call someone: grandparent, aunt, sister-in-law.
`classify_relations` uses every edge, including partner edges, so in-laws get the right name even
though they are not blood relatives. The layout that puts spouses on one row also uses partner
edges, for display only.

The offline viewer carries a port of both walks,
[`viewer/src/data/tree.ts`](gh:viewer/src/data/tree.ts), so an archive's family tree reads the
same with no server.

### Across connected families

Once families are linked, [`app/services/family_tree.py`](gh:app/services/family_tree.py) joins
linked people into one logical person and loads connected households nearest first, up to a
budget of 50 households. What a family sees of that combined tree is decided by one rule,
`visible_logical_ids`. The families it is directly linked with are shown in full. A household
reached only through another link shows only the people the degree walk places within four
degrees of the person the tree is drawn from. Farther families are never named, and their ids
never reach a client. A family that holds its own keys has names only its devices can open, so its
people appear in another family's tree without a name, as "Relative from" that family. A tree node carries only identity and demographics, never a medical fact.

Hereditary auto-share follows the same tree. A record flagged hereditary is shared with a
connected family only when the sharing policy allows it, the connection is accepted, the member
link is confirmed, the relative is within the policy's degree, and the record is not marked
private (`exclude_from_processing`). The connection is the consent gate; biology decides
relevance.

## Leaving a family

People leave families: a teenager grows up, a couple separates, someone closes their account.
The model supports this without ever letting a login hold two families at once.

**Move-out** gives a person their own copy and their own family.
[`move_out_member`](gh:app/services/moveout.py#move_out_member) builds a portable archive of that person's
slice of the data, creates a fresh personal family for them with `create_unit`, imports the
slice re-encrypted under the new family's key, and only then detaches the login from the old
family. It is one transaction, so a failure part-way cannot leave the login in two families.
What remains in the old family is the same person row, now managed, so its relationships
survive.

The move-out request chooses what the old family keeps:

| Retention | The old family keeps |
| --- | --- |
| `full_copy` (default) | Everything recorded about the person |
| `placeholder` | The person, their photo and relationships, and basic demographics |
| `placeholder_hereditary` | The placeholder, plus records flagged hereditary, so family history stays accurate |

The move-out itself only copies and detaches. For a placeholder mode, the same transaction
queues a person-scope erasure for the rest, which the erasure engine in
[`app/services/erasure/`](gh:app/services/erasure/) carries out asynchronously. A drift test
walks every foreign key to a person and requires each one to be swept or excluded with a
reason, so a newly added table cannot escape the purge unnoticed.

**Graduation** is the same machinery for a managed person who never had a login, such as a child
who comes of age. The family sends a graduation invitation; the person proves their own email,
creates a login, and the move-out runs in the same step. Their new family's recovery phrase is
shown only to them. Readings that phones and connectors store after the invitation was sent move
too ([ADR-0087](/adr/0087-handover-link-opens-later-entries)).

**Leaving** (`POST /families/{id}/leave`) is open to any role, for the leaver's own membership.
The leaver chooses what stays behind as `everything`, `placeholder`, `placeholder_hereditary` or
`nothing`, and can take a copy with them. Erasure itself runs asynchronously after the access cut;
see [Backups, restore and erasure](../security/backup-and-erasure-safeguards.md). A family's last
owner names a new owner. When nobody else can become one yet, the server refuses until the leaver
has seen a warning and accepted that the family will have no owner.

Optionally, both move-out and graduation propose a connection and a member link between the old
and new families, so hereditary awareness can keep flowing. The other family must accept both
before anything is shared.

The decision to let people leave with a copy is
[ADR-0024](/adr/0024-leaving-a-family-with-a-copy).

## The family is the encryption boundary

Because a family owns one data key, the family model and the encryption model are the same
model seen from two sides:

- **Co-members share a key.** Anyone with a membership can, through the server, read what that
  family holds, subject to their role. A connected family never touches another family's key.
- **The server decrypts.** In a zero-standing-key family, the default for a new install, the
  members' devices hold the keys and send them with each request; the server stores no key that
  opens the family on its own, and decrypts only while a key is in reach
  ([ADR-0059](/adr/0059-tno-zero-standing-key)). In a legacy family the family key is wrapped by
  the operator's master key, so the server can decrypt at any time
  ([ADR-0005](/adr/0005-server-held-keys-not-end-to-end)). Neither is end-to-end encrypted; see
  the [threat model](../security/threat-model.md).
- **Recovery is per family.** The family's keys are also wrapped by the family's recovery phrase,
  which is what lets an encrypted backup be restored on a fresh installation without the master
  key ([ADR-0010](/adr/0010-recovery-phrase-for-backups)).
- **After a co-member leaves a legacy family**, an operator can rotate the family's data key.
  Rotation re-encrypts the family's data under a fresh key and issues a new recovery phrase, so a
  phrase the departed person may have kept no longer opens the family's current data or new
  backups. In a zero-standing-key family the server stops answering a removed member, whose
  devices still hold the keys, and an owner can
  [change the keys](../security/encryption-model.md#changing-the-keys). See
  [Rotate a family's data key](../../how-to/self-hosting/rotate-a-family-key.md).
- **Erasing a family destroys the keys the server stores first**, before the asynchronous sweep
  deletes the rows. For a legacy family that makes its encrypted data unreadable at once.

## Known limits

- The tree is approximate. Degree of relatedness is path-based, not a true kinship coefficient,
  and a half-sibling counts as first degree, like a full sibling (relatedness still stops at
  their other parent).
- A managed person can be claimed once. There is no flow to transfer a claimed person between
  accounts.
- Accounts created under an older model that allowed several families per login are left as
  they are; nothing new can create one.
