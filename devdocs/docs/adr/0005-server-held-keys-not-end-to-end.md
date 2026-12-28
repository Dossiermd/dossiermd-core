---
title: "ADR-0005: Keys are held by the server, not end to end"
sidebar_label: "0005: Server-held keys"
sidebar_position: 5
sidebar_custom_props:
  area: "Encryption and privacy"
description: "Why the server holds the keys and can decrypt, what that enables, and what it costs users."
---

# ADR-0005: Keys are held by the server, not end to end

- **Status:** Accepted (storing the key on the server superseded by [ADR-0059](/adr/0059-tno-zero-standing-key) and [ADR-0089](/adr/0089-members-devices-hold-every-key))
- **Date:** 2026-06-29
- **Deciders:** Project maintainers

## Context

Medical fields are encrypted under per-family keys
([ADR-0004](/adr/0004-per-family-envelope-encryption)). That leaves the question of who can
unwrap those keys. If only the user's devices can, the system is end-to-end encrypted and
the server stores data it cannot read. If the server can, the server can do work on the data,
and whoever controls the server can read it.

The first commit's `SECURITY.md` named this as "the deliberate trade-off": "A server cannot run
RAG or agentic jobs over data it cannot read. True zero-knowledge encryption and server-side AI
over the same data are mutually exclusive." The same commit included a separate design
proposal for an optional self-custody mode, which describes the current model
as "encryption-first but operator-decryptable" and works through what a user-held key would
cost. That proposal is still unimplemented.

## Options considered

### End-to-end encryption, keys only on the user's devices

The provider stores ciphertext only. A server breach, a malicious operator or a legal demand
on the operator yields no medical content. The cost is that every feature that reads data on
the server must move to the devices or disappear. Sharing between people needs an asymmetric
key layer. Losing every device and the recovery key loses the data. Support and debugging
become blind.

### Optional self-custody per family

The proposal in the repository: keep server-held keys as the default, and let a family opt in
to holding its own key, with heavy jobs either run on a device or allowed through a short-lived
key lease the device grants. It keeps the claim honest per mode, but it is a large, separate
build (device workers, a lease protocol, an asymmetric sharing layer, re-keying) and has not
been started.

### Server-held keys, with a narrow and audited moment of decryption (chosen)

The server can unwrap a family's key, but only through one code path that records who did it,
for which family and when ([ADR-0008](/adr/0008-one-audited-plaintext-boundary)), only for one family and one
unit of work at a time, and never for records the user has marked private when the work is
automated ([ADR-0006](/adr/0006-data-tiers-and-processing-opt-out)).

## Decision

We **hold the keys on the server.** The master key lives with the deployment's key-management
component, and the server unwraps a family's data key whenever it needs plaintext.
DossierMD encrypts data on the server, with keys the operator controls. It is not end-to-end
encrypted and not zero-knowledge, and we say so wherever the encryption is described.

These features depend on the server being able to decrypt:

- **Search** across encrypted names, titles and document text, served from a per-family index
  built through the crypto boundary.
- **Reminders.** The worker rolls recurring events forward on its own, decrypting and
  re-encrypting their titles and notes, and refill alerts read regimen items.
- **Reports and links.** Physician reports, scheduled emailed reports and share links are
  built from plaintext on the server, so the recipient needs no key.
- **AI features.** Document text extraction and OCR, and the assistant's retrieval index, read
  decrypted content inside the deployment.
- **Background syncs and intake.** Wearable connectors, forwarded email and intake forms are
  processed and encrypted while the user is offline.
- **Many devices and many people.** Any signed-in device and any co-member of the family can
  read the family's data, with no key to copy between devices or exchange between people.
  Connections between families re-encrypt on the server.
- **Ordinary account recovery.** A forgotten password is reset by email. The password does not
  protect the key, so a reset never re-keys anything and loses no data.

## Consequences

The trade-off has a real cost to users, and we accept it on purpose:

- **The operator can read the data.** Whoever runs the server, or holds both its master key and
  its database, can decrypt every family on it. A hosted user has to trust the host. A
  self-hoster is the operator, which is why self-hosting is the option for anyone who will not
  extend that trust.
- **A compromise of the running server exposes data.** An attacker who gets code execution in
  the API process can read what it decrypts and ask for more unwraps. Moving the master key
  into a separate key service ([ADR-0032](/adr/0032-kms-sidecar)) or HashiCorp Vault means one
  compromise does not also yield the root key, and the key service counts how many distinct families the API
  unwraps in a time window and alerts past a threshold. It does not make the data unreadable
  to the running server.
- **Legal demands can reach content.** An operator served with a lawful order can comply.
- **Private does not mean hidden from the server.** Tier-2 records are still decrypted to show
  them to their owner and to export them. Tier 2 opts a record out of automated processing
  and outward sharing.
- **Every decryption leaves a trace.** Each unwrap is recorded in a `key_unwrap` audit row
  naming the actor (a user or a named worker) and the family; it does not keep the caller's
  reason. Unwraps within one
  live request are folded into one row that carries their count. The audit log helps detect
  misuse but does not prevent it. An operator with database access can alter the copy in the
  database; an optional off-database copy in write-once object storage makes that harder.
- **The door to self-custody stays open.** The stored shape (opaque ciphertext and a wrapped
  DEK) does not assume the server can unwrap it. A family-held key could be added without
  changing the storage format. It would cost the features listed above for that family.
- **Revisit if** users or deployments need provider-blind storage more than they need
  server-side features, or if on-device processing becomes good enough to replace them.

The [threat model](../explanation/security/threat-model.md) states what each kind of attacker
can and cannot read.

## Where it lives

- [`app/security/boundary.py`](gh:app/security/boundary.py#open_family_cipher): `open_family_cipher`, where
  the server unwraps a family key
- [`app/security/kms.py`](gh:app/security/kms.py): the key-management backends that hold the
  master key
- [`app/security/principal.py`](gh:app/security/principal.py): user and worker principals
- [`app/services/search_index.py`](gh:app/services/search_index.py),
  [`app/services/schedule.py`](gh:app/services/schedule.py),
  [`app/services/report_share.py`](gh:app/services/report_share.py) and
  [`app/rag/`](gh:app/rag/): examples of features that decrypt on the server
