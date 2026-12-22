---
title: "Reading paths"
sidebar_label: "Reading paths"
sidebar_position: 1.5
description: "Ordered routes through this site for a security reviewer, a self-hoster, a new contributor and an API user, each with a time budget and what every stop gives you."
---

# Reading paths

This page gives one ordered route through the site for each kind of reader. Each route has a time budget, and each stop says what you get from it. Read the stops in order: later pages assume the earlier ones. The times are for reading, not for doing the steps.

## Security reviewer: 30 minutes

For someone who wants to know, quickly, what DossierMD protects, what it does not, and whether the claims hold up.

1. [Security and privacy design](explanation/security/index.md) (3 minutes): the core guarantees on one page, and what each later page covers.
2. [The encryption model](explanation/security/encryption-model.md) (12 minutes): the key hierarchy, the algorithms and parameters, the single audited plaintext boundary, what stays in plaintext, the two custody modes for a family's keys, and why the server decrypts.
3. [Data tiers and the processing opt-out](explanation/security/data-tiers.md) (7 minutes): what "Keep private" does and does not do, and the one SQL predicate every outward path must use.
4. [Threat model and design limits](explanation/security/threat-model.md) (8 minutes): what each attacker, from an outsider to the operator, can and cannot read, and the trade-offs the design accepts on purpose.

At the end you can state the security model in a sentence: data is encrypted per family and decrypted on the server, which on a default install holds a family's key only while a member's request, a token or a short-lived job ticket supplies it, and every decryption is attributed and audited.

## Security reviewer: half a day

For an audit. This route repeats the 30-minute route, then goes through every mechanism and into the code. Each security page links the functions behind its claims; follow those links as you read.

1. The four pages of the 30-minute route (30 minutes).
2. [Security claims index](reference/security-claims.md) (10 minutes, then for lookups): each guarantee with the code that implements it and the test that pins it. Keep it open for the rest of the route.
3. [Architecture overview](explanation/architecture/overview.md) (15 minutes): the containers a deployment runs, the outside systems it talks to, and how one request reaches encrypted data.
4. [Sidecars and isolated runners](explanation/architecture/sidecars.md) (15 minutes): the key service, model host, virus scanner, parser runner and restore runner, and why each runs apart from the API.
5. [Authentication, sessions and account recovery](explanation/security/authentication-and-sessions.md) (25 minutes): OPAQUE sign-in and the older password-hash accounts, second factors, session tokens and revocation, step-up proof, and the ways back into an account.
6. [Sharing, invitations and capability links](explanation/security/sharing-and-links.md) (15 minutes): roles inside a family, invitations, how links for people without an account are stored hashed, limited and revoked, and when a link serves a copy sealed on a member's device.
7. [What an operator can see and do](explanation/security/operator-access.md) (15 minutes): the separate operator realm and its roles, what the console shows, and the limit that whoever runs the server can read what the server can decrypt.
8. [AI features and where data goes](explanation/security/ai-and-data-egress.md) (15 minutes): every AI feature, where it runs by default, and what an operator can send outside the deployment.
9. [Uploaded files, parsing and malware scanning](explanation/security/files-and-scanning.md) (15 minutes): how an upload is limited, identified, stored, scanned, parsed and served.
10. [Devices and offline data on phones](explanation/security/devices-and-offline-data.md) (15 minutes): what the phone apps keep, how it is sealed, and when it is wiped.
11. [Backups, restore and erasure](explanation/security/backup-and-erasure-safeguards.md) (15 minutes): why backups stay encrypted, what the recovery phrase restores, and how a restore avoids bringing back erased data.
12. [Browser and HTTP hardening](explanation/security/web-hardening.md) (15 minutes): headers, cache rules, the Content Security Policy, CORS, request limits and rate limits.
13. [Data tier reference](reference/data-tiers.md) (20 minutes): the private flag per domain, every plaintext column, and what each processing and egress path does with each tier. Use it to check the explanation pages against a complete list.
14. [Check the security claims yourself](tutorials/verify-the-security-claims.md) (45 minutes with a local installation): see the ciphertext, the context binding, the audit rows and the networks with your own eyes.
15. The security decisions (30 minutes): [ADR-0004](/adr/0004-per-family-envelope-encryption), [ADR-0005](/adr/0005-server-held-keys-not-end-to-end), [ADR-0006](/adr/0006-data-tiers-and-processing-opt-out), [ADR-0007](/adr/0007-aes-gcm-with-context-binding), [ADR-0008](/adr/0008-one-audited-plaintext-boundary), [ADR-0009](/adr/0009-capability-tokens-stored-hashed), [ADR-0025](/adr/0025-envelope-v2-and-encrypted-vectors), [ADR-0032](/adr/0032-kms-sidecar), [ADR-0059](/adr/0059-tno-zero-standing-key), [ADR-0060](/adr/0060-tno-metadata-and-connector-limits) and [ADR-0061](/adr/0061-device-sealed-outward-sharing). Each gives the options considered and what the choice costs.
16. The code (the rest of the time): start at [`app/security/`](gh:app/security/), with [`boundary.py`](gh:app/security/boundary.py), [`envelope.py`](gh:app/security/envelope.py) and [`kms.py`](gh:app/security/kms.py), then [`app/services/private_egress.py`](gh:app/services/private_egress.py) and the key service in [`kms/`](gh:kms/). The tests that pin the model are [`tests/test_crypto.py`](gh:tests/test_crypto.py) and the `tests/test_private_egress*.py` files. [Verify a release](how-to/security/verify-a-release.md) shows how to check that a release image is the one the project built.

If you find a problem, [report it privately](how-to/security/report-a-vulnerability.md).

## Self-hoster: from first run to a production install

For someone who will run DossierMD for their own family. Budget about two hours of reading, spread over the time it takes to do the steps. Do the two tutorials on test data before you install for real.

1. [Run DossierMD on your computer](tutorials/run-locally.md) (15 minutes): start the whole stack with Docker, create the first account and save its recovery phrase.
2. [Make your first backup and restore it](tutorials/first-backup-and-restore.md) (15 minutes): make both kinds of backup, delete the installation and bring the data back, so you know your backups work before you depend on them.
3. [Architecture overview](explanation/architecture/overview.md) (10 minutes): the containers you are about to run and what each one does.
4. [The encryption model](explanation/security/encryption-model.md) (10 minutes, the first half is enough): which keys exist and which ones you must never lose.
5. [Keep your installation private](how-to/self-hosting/keep-your-installation-private.md) (10 minutes): decide who can reach it before you install. We recommend your home network or a private tunnel, not the internet.
6. [Size your server](how-to/self-hosting/size-your-server.md) (5 minutes): what each container needs, before you choose a machine.
7. [Install DossierMD on a server](how-to/self-hosting/install-on-a-server.md) (20 minutes), with the [quick-start builder](how-to/self-hosting/generate-configuration.mdx) for your own files and commands: production settings, HTTPS through Caddy, the Compose override, the database and the first accounts.
8. [Serve DossierMD over HTTPS](how-to/self-hosting/serve-over-https.md) (10 minutes): what the app needs from the proxy, if yours is not the Caddy example.
9. [Configure your installation](how-to/self-hosting/configure.md) (15 minutes): the settings you are likely to change, grouped by task.
10. [Keep the master key in the KMS sidecar](how-to/self-hosting/run-the-kms-sidecar.md) (10 minutes): check that only the `kms` container holds the master key, and set its tokens.
11. [Back up and restore](how-to/self-hosting/back-up-and-restore.md) (15 minutes): what to back up, how often, and how to restore each kind. Set this up before anyone enters real records.
12. [Turn on malware scanning](how-to/self-hosting/enable-malware-scanning.md) (5 minutes): run the bundled ClamAV so every stored file is scanned before anyone can open or share it.
13. [Create an operator account](how-to/self-hosting/create-an-operator-account.md) (5 minutes): the first account for the operator console.
14. [Connect the mobile apps to your server](how-to/self-hosting/connect-the-mobile-apps.md) (5 minutes): type your server's address in the Android and iOS apps.
15. [Check your installation before real data goes in](how-to/self-hosting/go-to-production-checklist.md) (10 minutes): the gate. Do not enter real records until every item is ticked.
16. Optional features, as you need them (15 minutes): [Turn on the AI features](how-to/self-hosting/enable-ai-features.md) to run models inside your installation, and [Accept forwarded email](how-to/self-hosting/enable-email-in.md) to accept forwarded letters and results.
17. [Upgrade to a new release](how-to/self-hosting/upgrade.md) (5 minutes): back up, update, rebuild, migrate and check. Read it before your first upgrade, not during it.
18. [Release notes](/release-notes) and [Monitor your installation](how-to/self-hosting/monitor-your-install.md) (10 minutes): what each release needs from you, and what to watch between releases.
19. [Troubleshooting](how-to/self-hosting/troubleshooting.md) (5 minutes): skim it once so you recognise the messages later.

Keep [Configuration settings](reference/configuration.md), [Operator command line](reference/cli.md) and [Services, ports and networks](reference/services-and-ports.md) open for lookups. [Data protection facts](reference/data-protection-facts.md) lists what is stored where, for a data-protection assessment. The [key rotation guides](how-to/self-hosting/rotate-the-master-key.md) are for when you need them, not for the first install.

## Contributor: the first day

For a person or an AI agent making their first change. Budget about three hours of reading, plus the time to build and run the tests.

1. [Design principles](explanation/design/design-principles.md) (15 minutes): the rules every change follows, and where each one shows in the code.
2. [Repository layout](reference/repository-layout.md) (10 minutes): what each top-level directory holds.
3. [Set up a development environment](how-to/contributing/set-up-a-dev-environment.md) (15 minutes): what to install for the backend, the web apps, the offline viewer and the mobile apps.
4. [Run DossierMD on your computer](tutorials/run-locally.md) (15 minutes): a running stack to try your change against.
5. [Make your first contribution](tutorials/first-contribution.md) (20 minutes): change one sentence on web, Android and iOS, run the checks and open a draft pull request. It shows the whole workflow on a change that cannot break anything.
6. [Run the tests](how-to/contributing/run-the-tests.md) (15 minutes): every suite and check, run the way CI runs them.
7. [Cross-platform parity and shared logic](explanation/design/cross-platform-parity.md) (15 minutes): why the three patient apps change together, and how shared logic is kept as tested twins.
8. [The encryption model](explanation/security/encryption-model.md), the section on the single plaintext boundary (10 minutes): the one way code may read family data.
9. [Data tiers and the processing opt-out](explanation/security/data-tiers.md), the section on the egress rule (5 minutes): what any new export, share, report or agent path must filter.
10. [Ship a feature on every client](how-to/contributing/ship-a-feature-on-every-client.md) (15 minutes): the checklist for a user-facing change, from backend to offline viewer.
11. The how-to guide for the change you are making (15 minutes each): [Change an API endpoint or model](how-to/contributing/change-the-api.md), [Change shared client logic](how-to/contributing/change-shared-client-logic.md), [Write a database migration](how-to/contributing/write-a-migration.md) or [Rebuild the offline viewer](how-to/contributing/rebuild-the-offline-viewer.md).
12. [Tests and CI gates](reference/ci-gates.md) (10 minutes): what blocks a merge, and how to run each check locally.
13. [Work on DossierMD as an AI agent](how-to/contributing/work-as-an-ai-agent.md) (10 minutes): which guidance files to read and the rules agents break most often. It binds human contributors too.
14. [Write documentation](how-to/contributing/write-docs.md) (10 minutes): read it before your change alters something a page describes, because the page changes in the same pull request.

## API and integration user

For someone connecting a script, a home-automation system or an AI assistant to their own data. Budget about an hour.

1. [The public API and MCP servers](explanation/architecture/public-api-and-mcp.md) (15 minutes): what the token-authenticated `/api/v1` exposes, how personal access tokens and their scopes work, the MCP servers for AI assistants, and the Home Assistant integration as a worked example.
2. [Families, people and logins](explanation/design/family-model.md) (10 minutes): what a family, a person and a login are, which is what every API path and `member_id` refers to.
3. [Make your first API call](tutorials/first-api-call.mdx) (15 minutes): create a token, then read and write one reading.
4. [Find your API address](how-to/integrating/find-your-api-address.md) (5 minutes): the address to use on your own server, and how to check that it answers.
5. [HTTP API reference](/reference/api/dossiermd-api) (20 minutes, then for lookups): every public operation with its parameters, request bodies and responses, generated from the API schema.
6. [The API contract and code generation](explanation/design/api-contract.md), the section on internal routes and the public API (5 minutes): why `/api/v1` is a separate application, and the stability promise it makes that the internal routes do not.
7. [Data tiers and the processing opt-out](explanation/security/data-tiers.md) (7 minutes): why items marked "Keep private" never appear in public API lists.
8. [Glossary](reference/glossary.md) (5 minutes, then for lookups): the terms the reference uses.

Then the guide for what you are building: [Handle errors and status codes](how-to/integrating/handle-errors.mdx), [Work within rate limits](how-to/integrating/stay-within-rate-limits.mdx), [Read long lists](how-to/integrating/read-long-lists.mdx), [Make writes safe to retry](how-to/integrating/retry-writes-safely.mdx), [Connect an AI assistant](how-to/integrating/connect-an-ai-assistant.md) or [Set up the Home Assistant integration](how-to/integrating/set-up-home-assistant.md).
