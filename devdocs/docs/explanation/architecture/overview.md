---
title: "Architecture overview"
sidebar_label: "Overview"
sidebar_position: 1
description: "The people and systems DossierMD talks to, the containers a deployment runs, and how one request reaches encrypted data."
# Compiled as MDX for the system map below.
mdx:
  format: mdx
---

import { Diagram, Details, Detail, Facts, Legend } from "@site/src/components/diagram";
import { SystemMap } from "@site/src/components/sysmap";

# Architecture overview

This page gives the whole system on one screen: who uses DossierMD, which outside systems it
talks to, which processes a deployment runs, and what happens when a request reads encrypted
data. It is the starting point for self-hosters planning an install, reviewers checking where
data goes, and contributors looking for the right part of the code.

DossierMD is **API-first**. One FastAPI backend serves every client: the patient web app, the
Android and iOS apps, the operator console, the public developer API and the assistant
connector. Sensitive fields are encrypted in the database with per-family keys, and the server
decrypts them inside one audited boundary when a request needs them. That makes it server-side
encryption, not end-to-end encryption. Where a family's keys are kept depends on its custody
mode. A family created under `DM_TNO_MODE=enforce`, the setting the shipped `.env.example` and
`docker-compose.yml` use, is a zero-standing-key family: its members' signed-in apps hold the keys
and send them with each request, and the server stores none. A legacy family, created under
`compat`, has its key wrapped by the installation's master key. The
[encryption model](../security/encryption-model.md) explains exactly what each protects.

## The system on one map

The map shows every part of a self-hosted install as the [server install
guide](../../how-to/self-hosting/install-on-a-server.md) builds it: the clients, the reverse proxy,
the containers of [`docker-compose.yml`](gh:docker-compose.yml) on their Docker networks, and
what sits outside the server. Select a part to read what it does, what it holds, its port and where
it is explained, or choose **Show all** to read every part. The tables under the map list the same
connections and ports as text.

<Diagram
  title="A self-hosted install"
  caption="Each dashed box is a boundary: your server, and inside it the Docker networks. Only the default network can reach the internet, except for the recovery service's own SMTP connection; the internal networks have no route out. The chips in a part show what data or keys it holds, and in what state."
  defaultPart="api"
>

<SystemMap defaultPart="api" />

<Details>
<Detail part="web" title="Web app">

The patient web app is a single-page React app that runs in the browser. It loads from the reverse
proxy and calls the API under `/api` on the same origin, so the browser makes no cross-origin
calls. People who open a share link or a physician report use the same path, without an account.

<Facts>

- **Holds:** decrypted data in page memory while the app is open, a few local drafts and, for a zero-standing-key family, the family's keys while signed in. The browser keeps no offline copy.
- **Talks to:** the reverse proxy, over HTTPS on port 443.
- **Read more:** [The web, Android and iOS clients](clients.md), [Browser and HTTP hardening](../security/web-hardening.md)

</Facts>

</Detail>
<Detail part="console" title="Operator console">

The operator console is a separate React app for the people who run the installation, with its
own accounts and sign-in realm. In the install guide it has its own host name, and the proxy sends
its `/api` calls to the same API. Only operators need to reach it, so it can be limited to your
own network.

<Facts>

- **Holds:** the operator's session in the browser.
- **Talks to:** the reverse proxy, over HTTPS on port 443.
- **Read more:** [The operator console](operator-console.md), [What an operator can see and do](../security/operator-access.md)

</Facts>

</Detail>
<Detail part="android" title="Android app">

The Android app calls the API at `https://app.example.com/api/` in the install guide's layout. It
keeps an encrypted offline copy of recent family data and a queue of entries made offline. A
release build talks only to the project's own servers, so a self-hosted server needs a build of
your own.

<Facts>

- **Holds:** the offline copy and the queue, encrypted under a key held in the Android Keystore. For a zero-standing-key family it also holds the family's keys; it never receives a legacy family's data key.
- **Talks to:** the reverse proxy, over HTTPS on port 443.
- **Read more:** [Devices and offline data on phones](../security/devices-and-offline-data.md), [Connect the mobile apps to your server](../../how-to/self-hosting/connect-the-mobile-apps.md)

</Facts>

</Detail>
<Detail part="ios" title="iOS app">

The iOS app is a port of the Android app, with the same offline design. Its server address is a
default in the code, so pointing it at your server means changing that line and building the app
on a Mac.

<Facts>

- **Holds:** the offline copy and the queue, encrypted under a key held in the iOS Keychain, and a zero-standing-key family's keys.
- **Talks to:** the reverse proxy, over HTTPS on port 443.
- **Read more:** [Devices and offline data on phones](../security/devices-and-offline-data.md), [Connect the mobile apps to your server](../../how-to/self-hosting/connect-the-mobile-apps.md)

</Facts>

</Detail>
<Detail part="scripts" title="Scripts and Home Assistant">

People's own scripts and the Home Assistant integration call the public API at `/api/v1` with a
personal access token. The Home Assistant integration polls `GET /api/v1/measurements/latest` and
adds no sign-in path of its own.

<Facts>

- **Holds:** the personal access token. The server keeps only its hash.
- **Talks to:** the reverse proxy, over HTTPS on port 443, under `/api/v1`.
- **Read more:** [The public API and MCP servers](public-api-and-mcp.md), [HTTP API reference](/reference/api/dossiermd-api)

</Facts>

</Detail>
<Detail part="assistants" title="AI assistants">

An outside AI assistant that a patient connects reaches the patient MCP server at
`POST /api/v1/mcp`, after an OAuth sign-in whose discovery documents the proxy also passes to the
API. The connector is off until an operator turns on the `mcp_connector` flag. Whatever the
assistant reads goes to that assistant's provider, by the patient's choice.

<Facts>

- **Holds:** what it has read, under its provider's terms. Items marked "Keep private" never reach it.
- **Talks to:** the reverse proxy, over HTTPS on port 443.
- **Optional:** yes, off by default.
- **Read more:** [The public API and MCP servers](public-api-and-mcp.md), [AI features and where data goes](../security/ai-and-data-egress.md#the-assistant-connector-mcp)

</Facts>

</Detail>
<Detail part="edge" title="Reverse proxy">

A Caddy container named `edge` ([`deploy/edge/`](gh:deploy/edge/)) serves the built web app and
console with their browser security headers, and passes `/api` to the API. In
`compose.selfhost.yml` it is the only service with published ports, and it ends TLS with
automatic certificates. The development file runs the same image on `127.0.0.1:7401` and `:7402`
over plain HTTP.

<Facts>

- **Holds:** each request in plaintext between ending TLS and passing it on, and the TLS certificates. No DossierMD key.
- **Ports:** 80 and 443, published on the host, and 7402 for the operator console, published on the host's `127.0.0.1` unless `DM_ADMIN_BIND` says otherwise.
- **Talks to:** the API at `api:8000`, over HTTP on the default network. The API trusts its `X-Forwarded-For` header only from this service (`DM_TRUSTED_PROXY_PEERS=service:edge`).
- **Read more:** [Install DossierMD on a server](../../how-to/self-hosting/install-on-a-server.md), [Serve DossierMD over HTTPS](../../how-to/self-hosting/serve-over-https.md)

</Facts>

</Detail>
<Detail part="dev" title="Development servers">

A plain `docker compose up` runs `edge` on ports 7401 and 7402, serving the built apps with the
same security headers as a server install. For live reload, the `dev` profile starts two Vite
development servers in its place: `web` on 7401 and `admin` on 7402. Both pass `/api` to
`api:8000`. They send none of the security headers that a public installation needs, so only
use them on your own computer.

<Facts>

- **Ports:** 7401 and 7402 on the host's `127.0.0.1`. In development the API is also published there, on 7400.
- **Networks:** default. `web` also joins `recovery_cancel_internal`, to pass the cancel links in the recovery service's emails to that service.
- **Optional:** development only.
- **Read more:** [Services, ports and networks](../../reference/services-and-ports.md#web-and-admin)

</Facts>

</Detail>
<Detail part="api" title="API">

The FastAPI backend is the only process that answers clients. It checks access, reads and writes
the database, and decrypts a family's data inside the one audited boundary,
[`open_family_cipher`](gh:app/security/boundary.py#L1345), for one unit of work at a time. It runs
with a read-only filesystem and no Linux capabilities.

<Facts>

- **Holds:** decrypted data in memory during a request, and a family's data key for that unit of work. For a zero-standing-key family that key arrives with the request; for a legacy family the key service unwraps it. Under Compose the API never holds the master key.
- **Port:** 8000 inside the container. Development publishes it on the host's `127.0.0.1` as 7400; the install guide removes that.
- **Networks:** default, `data_internal`, `kms_internal`, `ai_internal` and `recovery_hsm_internal`.
- **Read more:** [The backend API](backend.md), [The encryption model](../security/encryption-model.md)

</Facts>

</Detail>
<Detail part="worker" title="Worker">

The worker runs the same code under arq: queued jobs such as document parsing, search indexing,
malware scans, health-connector syncs and archive builds, and scheduled jobs such as reminders,
retention and erasure. Each job opens a family's key under its own named identity, so the audit
log says which job read which family. For a zero-standing-key family a job can do that only with
a ticket that a member's request left for it, valid for at most 30 minutes.

<Facts>

- **Holds:** decrypted data in memory while a job runs, and that family's data key.
- **Port:** none. It answers no clients.
- **Networks:** the same as the API. It presents its own key-service token.
- **Read more:** [Background jobs and the worker](background-jobs.md)

</Facts>

</Detail>
<Detail part="clamav" title="Malware scanner">

A local ClamAV daemon checks uploaded files. The worker streams each stored upload to it, and the
API streams the files it parses on the spot, over clamd's INSTREAM protocol. No file leaves the
server. The scanner has no route out; a separate updater, `clamav-update`, fetches its virus
signatures and never sees a file.

<Facts>

- **Holds:** the bytes of the file being scanned, decrypted, in memory. Private files are scanned too.
- **Port:** 3310, reached by the API and the worker.
- **Optional:** yes. Start it with `docker compose --profile scan up` and set `DM_CLAMAV_HOST=clamav`.
- **Read more:** [Uploaded files, parsing and malware scanning](../security/files-and-scanning.md), [Turn on malware scanning](../../how-to/self-hosting/enable-malware-scanning.md)

</Facts>

</Detail>
<Detail part="pull" title="Model download">

`ollama-pull` is a one-shot job that downloads the chat model, and the vision model if one is
set, into the `ollama_models` volume that the local language model reads. It has internet access
so that `ollama` itself needs none, and it never sees health data.

<Facts>

- **Port:** none.
- **Optional:** yes. Run it with `docker compose --profile setup run --rm ollama-pull`.
- **Read more:** [Turn on the AI features](../../how-to/self-hosting/enable-ai-features.md)

</Facts>

</Detail>
<Detail part="db" title="PostgreSQL">

PostgreSQL 16 holds every row. Operational columns such as types, dates and units are plaintext,
so the server can filter and page without a key. Medical content is AES-256-GCM ciphertext under
the family's keys. A legacy family's data key is stored only wrapped by the master key and by its
recovery phrase. A zero-standing-key family's keys are stored only wrapped to each login's own
key pair and under its recovery phrase, which the server cannot open. Files are stored here too,
unless `DM_BLOB_BACKEND` names a filesystem or a bucket.

<Facts>

- **Holds:** Tier 0 plaintext, Tier 1 and Tier 2 ciphertext, and the wrapped family keys.
- **Port:** 5432, reached only by the API and the worker.
- **Networks:** `data_internal` only.
- **Read more:** [Data storage](data-storage.md), [Data tiers and the processing opt-out](../security/data-tiers.md)

</Facts>

</Detail>
<Detail part="redis" title="Redis">

Redis carries the job queue, the live-update events behind the change stream, and the rate-limit
counters. It is not a store of record, and the Compose file keeps no volume for it.

<Facts>

- **Holds:** job ids (not their content), events that name the changed resource, counters and, for zero-standing-key families, sealed job tickets that expire within 30 minutes.
- **Port:** 6379, reached only by the API and the worker.
- **Networks:** `data_internal` only.
- **Read more:** [Data storage](data-storage.md)

</Facts>

</Detail>
<Detail part="kms" title="Key service">

The key service holds the master key so that the API and the worker never do. With
`DM_TNO_MODE=enforce` it refuses to wrap or unwrap any family key. It evaluates the per-user
function behind OPAQUE sign-in, issues the hourly keys that members' apps seal their family keys
to, gives the worker the keys that open its job tickets, and wraps the secrets that are not
family keys: authenticator-app secrets, Email in address tokens and connector credentials. Under
`compat` it also wraps and unwraps legacy families' keys. It has no database, no outbound network
and no published port. An installation can instead keep the key in the API process (`local`) or
in HashiCorp Vault (`vault`), and then runs without this container.

<Facts>

- **Holds:** the master key, in memory.
- **Port:** 8002, reached only by the API and the worker.
- **Networks:** `kms_internal` only, so the model containers cannot ask it for keys.
- **Read more:** [Sidecars and isolated runners](sidecars.md#kms-the-key-service), [Keep the master key in the KMS sidecar](../../how-to/self-hosting/run-the-kms-sidecar.md)

</Facts>

</Detail>
<Detail part="recovery" title="Recovery service">

The recovery service runs the 72-hour recovery escrow of zero-standing-key families and holds one
half of the key of an emergency release. It times each wait on its own clock and sends its own
warning emails, so a process that controls the API or the database can neither shorten a wait nor
suppress a warning. The feature stays off until the API has `DM_RECOVERY_HSM_TOKEN` and real
outgoing email.

<Facts>

- **Holds:** the escrow's private key, derived from `DM_RECOVERY_HSM_SEED`, and its own SQLite file of holds and timers. The API and the worker hold a token for it, not the seed.
- **Port:** 8003, not published on the host.
- **Networks:** `recovery_hsm_internal`, where only the API and the worker call it; `recovery_cancel_internal`, where `edge` (or the `web` dev server) passes it only `/recovery-hsm/public/`, the cancel links from its emails; and `recovery_hsm_egress`, its one route out, used for SMTP. On a server, your reverse proxy must pass that prefix in the dev server's place.
- **Read more:** [Sidecars and isolated runners](sidecars.md#recovery-hsm-the-recovery-service), [Recovery service settings](../../reference/configuration.md#72-hour-recovery-service)

</Facts>

</Detail>
<Detail part="ai" title="AI sidecar">

The AI sidecar embeds text for search, routes the assistant's chat to the language model,
transcribes speech and forwards OCR requests. Its embedding and speech models are downloaded when
the image is built, and it then runs offline. Docker gives its network no route out, whatever the
application's settings say.

<Facts>

- **Holds:** the text, audio or image it is processing, decrypted, in memory. Items marked "Keep private" are never sent to it.
- **Port:** 8001, reached by the API and the worker.
- **Networks:** `ai_internal` only.
- **Read more:** [AI features and where data goes](../security/ai-and-data-egress.md), [Sidecars and isolated runners](sidecars.md)

</Facts>

</Detail>
<Detail part="ollama" title="Local language model">

Ollama serves the chat model, `llama3.2:3b` by default, to the AI sidecar over an
OpenAI-compatible API. It downloads nothing itself: its models come from the model download job.

<Facts>

- **Holds:** prompts and answers in memory, and the models in the `ollama_models` volume.
- **Port:** 11434, reached only by the AI sidecar.
- **Networks:** `ai_internal` only.
- **Read more:** [Turn on the AI features](../../how-to/self-hosting/enable-ai-features.md)

</Facts>

</Detail>
<Detail part="parser" title="Parser runner">

The parser runner reads uploaded documents in throwaway, restricted jobs: containers on a
separate Linux host, or child processes in a locked-down sidecar, which `compose.selfhost.yml`
starts. The API and the worker call it at `DM_PARSER_RUNNER_URL`, which must resolve to a private
address. Without it, document uploads, health-data file imports
and voice logging answer that document processing is unavailable.

<Facts>

- **Holds:** the document being read, decrypted, for the length of one job. Private documents are not parsed.
- **Optional:** yes; off while `DM_PARSER_RUNNER_URL` is empty.
- **Read more:** [Uploaded files, parsing and malware scanning](../security/files-and-scanning.md)

</Facts>

</Detail>
<Detail part="internet" title="Outside services">

Only the containers on the default network can reach the internet: the API, the worker, the
scanner and the model download job, and in a server install the proxy. The recovery service
has an outbound network of its own, which it uses only to send its warning emails over SMTP. What
each of them can send, when, and the setting that stops it, is on [Outbound connections from the
server](outbound-connections.mdx).

<Facts>

- **On by default:** the ICD-10-CM code download on the worker's first start (an empty `DM_ICD10_CODES_URL` turns it off), and a daily release check for each catalogue that has been imported (`DM_CATALOG_RELEASE_CHECK_ENABLED=false` turns it off).
- **Read more:** [Outbound connections from the server](outbound-connections.mdx), [Data protection facts](../../reference/data-protection-facts.md#outbound-connections)

</Facts>

</Detail>
</Details>

<Legend only={["tier0", "tier1", "tier2", "cipher", "plain", "key", "wrapped", "boundary", "arrow"]} />

</Diagram>

[The C4 model](c4-model.mdx) draws the same system at three levels, from the people around it down to the packages inside the API, and is checked against the code on every build.

### Connections

| From | To | Protocol and port | Network |
| --- | --- | --- | --- |
| Browsers, phone apps, scripts, AI assistants | Reverse proxy `edge` | HTTPS on 443, and HTTP on 80 for certificates and redirects | the internet to your host |
| Reverse proxy `edge` | `api` | HTTP, 8000 | default |
| Dev servers `web` and `admin` (development only) | `api` | HTTP, 8000 | default |
| `api`, `worker` | `db` | PostgreSQL, 5432 | `data_internal` |
| `api`, `worker` | `redis` | Redis, 6379 | `data_internal` |
| `api`, `worker` | `kms` | HTTP with a service token, 8002 | `kms_internal` |
| `api`, `worker` | `ai` | HTTP, 8001 | `ai_internal` |
| `api`, `worker` | `recovery-hsm` | HTTP with a service token, 8003 | `recovery_hsm_internal` |
| Reverse proxy or `web` dev server | `recovery-hsm` | HTTP, only the `/recovery-hsm/public/` prefix, 8003 | `recovery_cancel_internal` |
| `recovery-hsm` | Your SMTP relay | SMTP | `recovery_hsm_egress` |
| `ai` | `ollama` | HTTP, OpenAI-compatible API, 11434 | `ai_internal` |
| `api`, `worker` | `clamav` (optional) | clamd INSTREAM, 3310 | `scan_internal` |
| `api`, `worker` | Parser runner (optional) | HTTP or HTTPS with a bearer token, at `DM_PARSER_RUNNER_URL` | your private network |
| `api`, `worker`, `clamav-update`, `ollama-pull`, `edge` | Outside services | see [Outbound connections from the server](outbound-connections.mdx) | default |

### What is published on the host

| Layout | Published ports |
| --- | --- |
| Server install | 80 and 443 (`edge`) for the web app, and 7402 (`edge`) for the operator console, on `127.0.0.1` by default |
| Plain `docker compose up`, for development | 7400 (`api`), 7401 (`web`), 7402 (`admin`) |

Every other port on the map is reachable only from containers on the same Docker network. The
[services and ports reference](../../reference/services-and-ports.md) lists each service's image,
volumes and health check.

## System context

This diagram shows DossierMD as one box, with the people who use it and the outside
systems it can reach.

```mermaid
flowchart LR
  patient["Patient or family member"]
  caregiver["Caregiver"]
  clinician["Clinician with a share link"]
  operator["Operator"]
  dmd["DossierMD deployment"]:::focus
  wearables["Wearable and health clouds"]
  mail["Email services"]
  refdata["Public reference data"]
  extai["External AI provider"]
  patient -->|"web, Android, iOS"| dmd
  caregiver -->|"web, Android, iOS"| dmd
  clinician -->|"browser, no account"| dmd
  operator -->|"console and CLI"| dmd
  dmd -->|"OAuth sync"| wearables
  dmd <-->|"SMTP out, forwarded mail in"| mail
  dmd -->|"catalogue imports"| refdata
  dmd -.->|"off by default"| extai
```

The people:

- **A patient or family member** signs in to a family and keeps records for themselves and the
  people they look after. A family can hold people who have no login at all, such as children.
  The [family model](../design/family-model.md) covers families, people and logins.
- **A caregiver** is a family login with a role that lets them follow and update other people's
  records. The role decides what they can change; a `viewer` can only read.
- **A clinician** receives a share link or a report. They open it in a browser without an
  account. The link is a capability token that the server stores only as a hash
  ([sharing and links](../security/sharing-and-links.md)).
- **An operator** runs the deployment. They use the separate
  [operator console](operator-console.md) and the `python -m app.cli` command line.

The outside systems, and when each one is contacted:

- **Wearable and health clouds.** Server-side connectors pull data from vendors such as
  Withings, Oura, Dexcom and Polar over OAuth, once an operator has configured that vendor's
  client credentials. The list lives in
  [`integration_registry.py`](gh:app/services/integration_registry.py). Phone health stores
  (Health Connect on Android, HealthKit in the iOS port) are read on the phone, and the app posts
  the readings to the API. The apps connect FreeStyle Libre (LibreView) on the phone, so that
  account's password does not reach the server
  ([ADR-0027](/adr/0027-cgm-credentials-stay-on-the-phone)).
- **Email services.** The API sends mail (invitations, notices, digests) through an SMTP relay
  that the operator configures. The optional Email in feature accepts forwarded mail, either from
  a provider's inbound webhook or from an IMAP mailbox that the worker polls.
- **Public reference data.** The worker can import food, supplement and medical-code catalogues,
  which sends no user data. With `DM_WEATHER_SYNC_ENABLED` on, it also fetches weather for the
  trigger finder; each request names only a coarse grid cell, about 55 km across, never an
  address or any health data. An optional breached-password check (`DM_PASSWORD_HIBP_ENABLED`,
  off by default) sends the first five characters of a password's SHA-1 hash to the Pwned
  Passwords range API. It can run only for the older password-hash accounts under
  `DM_TNO_MODE=compat`; with OPAQUE sign-in the server never receives a password to check.
- **An external AI provider.** By default every model runs inside the deployment, on a network
  with no internet access. An operator can point the assistant at an outside provider only by
  turning on `DM_AI_EXTERNAL_ENABLED` and configuring the provider
  ([AI and data egress](../security/ai-and-data-egress.md)).

There are no push-notification services. The apps learn about changes through a live event
stream, and the Android app also polls its notification feed in the background.

## Containers

A deployment is a small set of processes. The reference layout is
[`docker-compose.yml`](gh:docker-compose.yml), and the service names below are the names used
there. The [services and ports reference](../../reference/services-and-ports.md) lists every
port and network.

The core path carries every client request to the database:

```mermaid
flowchart TB
  clients["Browsers and phone apps"]
  proxy["Reverse proxy with TLS"]
  web["web: patient app"]
  admin["admin: operator console"]
  api["api: FastAPI"]
  worker["worker: arq"]
  db[("db: PostgreSQL")]
  redis[("redis")]
  blobs[("Blob store")]
  clients --> proxy
  proxy --> web
  proxy --> admin
  proxy --> api
  api --> db
  api --> redis
  api --> blobs
  worker --> db
  worker --> redis
  worker --> blobs
```

- **`web`** serves the patient single-page app, and **`admin`** serves the operator console.
  Both are static React builds, served by `edge` in the compose file too. With the `dev` profile
  they run as Vite development servers instead, which pass `/api` through to the API. Both sign in through the browser session
  transport, which the API accepts only with `DM_SESSION_MODE=enforce`. The compose file and
  `.env.example` default to `prepare`, where the API refuses browser sign-in with a 503
  `session_not_enabled`; the phone apps are not affected.
- **`api`** is the FastAPI application ([the backend API](backend.md)). It is the only process
  that answers clients.
- **`worker`** runs the same code base under arq. It takes queued jobs and runs scheduled ones
  ([background jobs](background-jobs.md)).
- **`db`** is PostgreSQL 16. **`redis`** carries the job queue, the live-update fan-out and rate
  limits. Encrypted files sit either in PostgreSQL or in a separate blob store on a filesystem or
  in S3-compatible storage ([data storage](data-storage.md)).
- **A reverse proxy** terminates TLS in front of the three public services. The compose file
  publishes ports directly for local use and does not include a proxy; a server install adds one
  ([install on a server](../../how-to/self-hosting/install-on-a-server.md)).

Around the core sit the sidecars: processes that do one sensitive job and are kept apart from
the API on purpose.

```mermaid
flowchart LR
  api["api"]
  worker["worker"]
  kms["kms: key service"]
  ai["ai: model host"]
  ollama["ollama: local LLM"]
  clamav["clamav: scanner"]
  parser["Parser runner"]
  cli["Operator CLI"]
  restore["Restore runner"]
  api --> kms
  worker --> kms
  api --> ai
  worker --> ai
  ai --> ollama
  api --> clamav
  worker --> clamav
  api --> parser
  worker --> parser
  cli --> restore
```

- **`kms`** holds the master key. In the compose layout the API and worker never do: they ask
  it for the few operations that need it, which under `DM_TNO_MODE=enforce` no longer include
  unwrapping a family's key. A deployment can instead keep the key in the API process
  (the `local` backend) or in HashiCorp Vault.
- **`ai`** hosts the embedding, speech-to-text and chat models, and **`ollama`** serves the local
  language model. Both sit on a Docker network with no route to the internet.
- **`clamav`** scans uploaded files. It is behind the `scan` profile and is off by default.
- **The parser runner** parses untrusted documents in throwaway, restricted jobs.
  `compose.selfhost.yml` runs it as a locked-down sidecar; a larger install can run it on a
  dedicated Linux host instead. The development file does not start it.
- **The restore runner** is a container the operator CLI starts to check a backup file before
  any of it is written to the database.

[Sidecars and isolated runners](sidecars.md) explains each one, why it is separate, and what
happens when it is missing.

## A request, end to end

This sequence follows one ordinary read, `GET /families/{family_id}/records`, through the API.
It shows the pattern every encrypted read follows: check access, select rows by their plaintext
columns, open the family's key for one unit of work, decrypt, and write an audit row. The diagram
shows a zero-standing-key family, the kind a default install creates.

```mermaid
sequenceDiagram
  participant C as Client
  participant A as api
  participant P as PostgreSQL
  C->>A: GET /families/ID/records with X-Vault-Grant
  A->>P: Validate session and membership
  A->>P: Select medical_records by Tier 0 columns
  A->>P: Take shared family crypto lock, read family_keys
  A->>A: Open the family key from the grant
  A->>P: Insert key_unwrap audit row
  A->>A: Decrypt each title and body with AAD record:ID
  A->>P: Insert record_read audit row and commit
  A-->>C: 200 with the decrypted records
```

Step by step, in [`list_records`](gh:app/api/records.py):

1. The `require_family_access` dependency in [`app/deps.py`](gh:app/deps.py) validates the
   access token and checks that the caller belongs to the family in the path.
   A family ID that the caller does not belong to gets a 403, whatever record IDs follow it.
2. The handler selects `medical_records` rows using only plaintext columns (`member_id`,
   `record_type`, `occurred_on`). No key is needed to filter or page.
3. [`open_family_cipher`](gh:app/security/boundary.py#L1345) takes the family's crypto lock in
   shared mode (a read) and loads the family's row from `family_keys`. For a zero-standing-key
   family it opens the key that the request's `X-Vault-Grant` header carries, sealed to an hourly
   key from the key service; with no grant it answers `428 vault_locked`. For a legacy family it
   asks the key service to unwrap the stored data key. Either way it records a `key_unwrap` audit
   row and yields a cipher for this unit of work only.
4. The handler decrypts each row's `title_ciphertext` and `body_ciphertext`. AES-GCM associated
   data binds each blob to its own record, so a blob copied into another row fails to decrypt.
5. The handler records a `record_read` audit row. The session dependency commits on success and
   rolls back on any error.

A write follows the same shape with an exclusive lock, and may stage follow-up work (search
indexing, file scanning, hereditary propagation) that runs only after the transaction commits.
[The backend API](backend.md) covers both paths.

## In this section

- [The backend API](backend.md): how the FastAPI app is assembled, its layers, auth
  dependencies, the crypto boundary, errors and idempotency.
- [Background jobs and the worker](background-jobs.md): queued and scheduled work, durable job
  rows, and locking.
- [Sidecars and isolated runners](sidecars.md): `kms`, `ai`, `ollama`, `clamav`, the parser
  runner and the restore runner.
- [Data storage](data-storage.md): the schema's shape, plaintext and encrypted columns, vectors,
  blobs, Redis, measurement chunks and rollups, and migrations.
- [The web, Android and iOS clients](clients.md): the three patient apps, the Wear OS
  companion, the shared package and how they talk to the API.
- [The offline archive viewer](offline-viewer.md): the read-only app inside every portable
  archive.
- [The operator console](operator-console.md): the separate app and auth realm for operators.
- [The public API and MCP servers](public-api-and-mcp.md): `/api/v1`, personal access tokens,
  the assistant connectors and the Home Assistant integration.

The design reasons behind this shape are recorded as decisions: one API-first backend
([ADR-0001](/adr/0001-api-first-fastapi-backend)), PostgreSQL, Redis and a worker
([ADR-0002](/adr/0002-postgres-redis-and-a-worker)), the family as the tenancy and encryption
boundary ([ADR-0003](/adr/0003-family-as-the-tenancy-boundary)), and one audited plaintext
boundary ([ADR-0008](/adr/0008-one-audited-plaintext-boundary)).
