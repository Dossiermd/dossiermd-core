---
slug: /explanation/security
title: "Security and privacy design"
sidebar_label: "Overview"
sidebar_position: 0
description: "An overview of how DossierMD protects health data: what it guarantees, what it does not, and where each part of the design is explained."
---

# Security and privacy design

This section explains how DossierMD protects health data, for anyone who wants to check the design rather than take it on trust: security engineers, auditors and privacy-minded users. Every page states its limits and links to the code that implements each claim.

## The core guarantees

**Health data is encrypted at rest, one key per family.** Each family has its own 256-bit data key, which encrypts every medical field and file with AES-256-GCM. Each ciphertext is bound to its family and row, so it cannot be moved and still decrypt. How the family keys are kept depends on the family's custody mode. In a family with a server-held key, a master key, kept in a separate key service in the default Compose setup, protects the family keys, and a copy of the database or the file store does not reveal medical content without the master key. A family created under `DM_TNO_MODE=enforce`, which production requires, has no key on the server at rest: the signed-in apps hold its keys and send them with the requests that need them, and a copy of the database does not reveal its medical content even with the master key. In both modes plaintext metadata such as dates is still visible in a copy; names and file names are too in a family with a server-held key. See [The encryption model](encryption-model.md).

**Plaintext comes from one audited place.** Code reads plaintext family data only through one function, `open_family_cipher`, which records which principal opened which family's key and when (not why), and clears the key when the work ends. Key rotation and recovery-phrase operations handle wrapped keys directly; the encryption model lists them. Each background job runs under its own named identity, so the audit log says which job read which family. See [The encryption model](encryption-model.md#the-single-plaintext-boundary).

**Private items stay out of automated processing and outward sharing.** A person can mark a record, document, medication, lab panel, cycle day, pregnancy or treatment cycle "Keep private"; genetic variants are private by default. Search indexing, the assistant, document parsing, reports, shares, the public API and digests then leave it out, enforced by one SQL filter applied before anything is decrypted. There are two outward exceptions: an emergency release whose grant the owner set up to include private records and documents, and the emergency card, which a family member prints or shares from the app and which says on screen when it includes private entries. The family's own copies still include it: the readable export and the portable archive carry private items, and the malware scanner still checks private files. See [Data tiers and the processing opt-out](data-tiers.md) and the [Data tier reference](../../reference/data-tiers.md).

**Backups stay encrypted, and erasure destroys the key.** A family backup carries its medical content only as ciphertext, with a copy of the family key wrapped by the family's recovery phrase, so it can be restored on any server, and on none without the phrase. Erasing a family deletes the keys the server stores for it at once (in a zero-standing-key family, members' devices hold their copies until they next reach the server); a restore refuses an erased family and replays erasures before the server serves again. See [Backups, restore and erasure](backup-and-erasure-safeguards.md).

:::warning[What DossierMD does not promise]
DossierMD is **not** end-to-end encrypted and **not** zero-knowledge. In a family with a server-held key, the operator of an installation, and anyone who fully compromises its server, can read the data. In a zero-standing-key family they can read what passes through the server while requests or worker jobs carry the family's keys. "Keep private" is a processing rule; in a zero-standing-key family it also puts the item under a separate private key. It does not hide items from other members of the same family. The [threat model](threat-model.md) states what each kind of attacker can and cannot read.
:::

## Pages in this section

Core design:

- [The encryption model](encryption-model.md): keys, algorithms, context binding, the plaintext boundary, rotation and what stays in plaintext
- [The life of a reading](life-of-a-reading.mdx): one measurement from the phone to a backup and an export, with what is encrypted at each step
- [Data tiers and the processing opt-out](data-tiers.md): the three tiers, "Keep private", and the rule every egress path follows
- [Backups, restore and erasure](backup-and-erasure-safeguards.md): backup encryption, the recovery phrase, restore safeguards, erasure, retention and leaving a family
- [What an attacker gets](what-an-attacker-gets.mdx): tick what is compromised and see which data becomes readable, and why
- [Threat model and design limits](threat-model.md): each actor, what they can read, and the trade-offs the design accepts

Surfaces:

- [Authentication, sessions and account recovery](authentication-and-sessions.md)
- [Devices and offline data on phones](devices-and-offline-data.md)
- [Sharing, invitations and capability links](sharing-and-links.md)
- [Uploaded files, parsing and malware scanning](files-and-scanning.md)
- [Outbound connections from the server](../architecture/outbound-connections.mdx): every connection the server can open on its own, its default and the setting that stops it
- [AI features and where data goes](ai-and-data-egress.md)
- [What an operator can see and do](operator-access.md)
- [Browser and HTTP hardening](web-hardening.md)

Reference:

- [Data tier reference](../../reference/data-tiers.md): every egress path and what it does with private data
- [Security claims index](../../reference/security-claims.md): each guarantee, the code that implements it and the test that pins it
- [Data protection facts](../../reference/data-protection-facts.md): what is stored where, retention, and every outbound connection

Check it and report problems:

- [Check the security claims yourself](../../tutorials/verify-the-security-claims.md): look at the ciphertext, the audit rows and the networks on your own installation
- [Verify a release](../../how-to/security/verify-a-release.md)
- [Report a security vulnerability](../../how-to/security/report-a-vulnerability.md)

