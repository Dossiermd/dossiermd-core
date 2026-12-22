---
title: "Sidecars and isolated runners"
sidebar_label: "Sidecars and runners"
sidebar_position: 4
description: "The key service, model host, local LLM, virus scanner, parser runner and restore runner: what each does, why it is separate, and what happens without it."
---

# Sidecars and isolated runners

Six processes sit beside the API and worker: `kms`, `ai`, `ollama`, `clamav`, the parser runner
and the restore runner. Each does one job that is either sensitive (holding the master key,
seeing decrypted text) or risky (reading files an attacker may have crafted). Running that job
in its own process, on its own network, limits what a fault or a compromise in one place can
reach. This page covers each one in turn.

## The networks

The compose file draws the boundaries with Docker networks. Five of the seven are marked
`internal: true`, which means Docker gives them no route to the internet. This is a control the
application cannot turn off by mistake. The diagram shows four of them; the three that belong to
the recovery service are described [below](#recovery-hsm-the-recovery-service).

```mermaid
flowchart LR
  api["api"]
  worker["worker"]
  db["db"]
  redis["redis"]
  kms["kms"]
  ai["ai"]
  ollama["ollama"]
  clamav["clamav"]
  defnet(["default: internet access"])
  datanet(["data_internal"])
  ainet(["ai_internal"])
  kmsnet(["kms_internal"])
  scannet(["scan_internal"])
  api --- defnet
  api --- datanet
  api --- ainet
  api --- kmsnet
  api --- scannet
  worker --- defnet
  worker --- datanet
  worker --- ainet
  worker --- kmsnet
  worker --- scannet
  db --- datanet
  redis --- datanet
  kms --- kmsnet
  ai --- ainet
  ollama --- ainet
  clamav --- scannet
```

- **`data_internal`** holds the database and Redis. Only the API and worker join it, so the
  frontends, the scanner and the model and key services cannot reach the data stores.
- **`ai_internal`** holds `ai` and `ollama`, the two processes that receive decrypted text and
  audio. With no route out, the shipped Compose layout enforces "no health data leaves the
  deployment for inference" in Docker, not only by a setting. To use an external provider on
  purpose, an operator must both set `DM_AI_EXTERNAL_ENABLED=true` and attach `ai` to a network
  with a route out; the setting alone opens no route.
- **`kms_internal`** holds the key service. Only the API and worker join it, so the model
  containers, which see decrypted data, cannot ask it for keys.
- **`scan_internal`** holds `clamav`, which receives decrypted files. Only the API and worker
  join it, and it has no route out.
- **`default`** has normal internet access, for the services that must call out: the API and
  worker (mail, OAuth connectors, catalogues) and `clamav-update` (signature updates, no files). The web and admin
  frontends are here too.

The API, worker and key service also run with a read-only root filesystem, no Linux
capabilities and `no-new-privileges`, so a compromised process cannot write tools to disk or
gain privileges through a setuid binary. The
[services and ports reference](../../reference/services-and-ports.md) lists every port.

## kms: the key service

**What it does.** [`kms/`](gh:kms/) is a small FastAPI service that holds the master key. Its
routes fall into three groups:

- `POST /wrap` and `POST /unwrap` for wrapped secrets: authenticator seeds, Email in address
  tokens, connector credentials and, under `DM_TNO_MODE=compat`, legacy families' data keys.
  With `DM_TNO_MODE=enforce`, the setting the shipped Compose file uses and production requires,
  it refuses every wrap and unwrap of a family key with a 403.
- The routes the zero-standing-key custody mode needs, each using a key derived from the master
  key: `POST /oprf/evaluate` for OPAQUE sign-in, `GET /grant-epochs` for the signed hourly keys
  that members' apps seal their family keys to, `POST /pub-vault/mac` for the tag that protects a
  family's stored public key against a swap, and `GET /worker-epochs` for the keys that open
  worker job tickets, which it gives to the worker's token only.
- `GET /health`, and `GET /tripwires` for alert counters.

It has no database, no filesystem, no document parsing, no outbound network and no published
port.

**Why it is separate.** With the `local` key backend, the master key lives in the API and worker
processes for their whole lifetime. Those are the same processes that read uploaded files and
hold the database connection. A remote-code-execution bug there would expose the root of every
family's encryption. With the key service, the same bug yields a service token instead. The
attacker can ask for unwraps, which the key service rate-limits and logs, but cannot take the
key away. Under `enforce` there is no family key to ask for: the attacker is left with the keys
that members' requests bring while they are in place
([threat model](../security/threat-model.md#attacker-running-code-in-the-api)).

The key service is also where bulk-theft alarms live, because an attacker inside the API
controls the API's own logs but not this process:

- The API and worker present different tokens (`DM_KMS_SERVICE_TOKEN` and
  `DM_KMS_WORKER_TOKEN`), so the service knows which one is asking.
- For legacy families, it counts how many distinct families the API unwraps in a time window. A real user's request
  touches one family; bulk theft touches many. Crossing `DM_KMS_API_SPREAD_ALERT` logs a
  `kms.alert` line, and the optional `DM_KMS_API_SPREAD_LIMIT` (off by default) refuses new
  families for the rest of the window. The spread alarm watches the API's token; the
  [threat model](../security/threat-model.md#attacker-running-code-in-the-api) explains the
  worker's position.
- Canary families, created with `python -m app.cli create-canary` and listed in
  `DM_KMS_CANARY_FAMILIES`, raise an alert if anything ever unwraps them. Under `enforce` a
  family unwrap is refused before this check, so the family spread count and the canaries detect
  nothing there.
- Each family has a fair share of unwrap capacity, so one busy family cannot starve the rest. A
  refusal reaches the client as a retryable 503 `kms_busy`.

**How it is called.** The API and worker use `ServiceKMS` in
[`app/security/kms.py`](gh:app/security/kms.py), over `http://kms:8002` on `kms_internal`. The
wrap format is byte-identical to `LocalKMS`, so moving an existing install from `local` to
`service` needs no re-wrapping. The compose file forces `DM_KMS_BACKEND=service` for both
processes and blanks `DM_MASTER_KEY` in their environment, so the key exists only in the `kms`
container. A HashiCorp Vault transit backend (`vault`) is also implemented.

**Without it.** If the backend is `service` and the key service is down, nothing that needs it
can run: unwrapping a legacy family's key, an OPAQUE sign-in, or fetching the next hourly key
that members' apps seal their family keys to. `/readyz` answers 503 while `/healthz` stays up, so a load balancer stops
sending traffic instead of restarting the API. An install that does not want a separate process
can use the `local` backend; production refuses `local` unless `DM_ALLOW_LOCAL_KMS_IN_PROD` is
set, which is meant for a single-household install where the operator is also the data owner.
See [keep the master key in the KMS sidecar](../../how-to/self-hosting/run-the-kms-sidecar.md)
and [ADR-0032](/adr/0032-kms-sidecar).

## recovery-hsm: the recovery service

**What it does.** [`recovery_hsm/main.py`](gh:recovery_hsm/main.py) serves the
[72-hour recovery escrow](../security/authentication-and-sessions.md) of zero-standing-key
families and one half of the key of an [emergency release](../security/sharing-and-links.md).
It holds the escrow's private key, derived from `DM_RECOVERY_HSM_SEED`, and keeps each hold and
its timer in its own SQLite file. The escrow covers a family's standard keys only, never the key
of its private items. After the wait, it re-seals the keys to the device that asked, so they do
not pass through the API in the clear.

**Why it is separate.** It times each hold with its own clock and sends its own warning emails
over its own SMTP connection, so a process that controls the API or the database can neither
shorten a hold nor suppress the warning. The API and worker hold a token for it, not its seed.
Whoever holds the seed and a database copy can open the escrowed keys.

**Its networks.** The API and worker call it on `recovery_hsm_internal`. The web server reaches
it on `recovery_cancel_internal` and forwards only `/recovery-hsm/public/`, the cancel links from
its emails. `recovery_hsm_egress` is its one route out, for SMTP. It publishes no port.

**Without it.** The escrow and escrowed emergency access stay off until the API has
`DM_RECOVERY_HSM_TOKEN` and real outgoing email
([configuration](../../reference/configuration.md#72-hour-recovery-service)). Recovery by
recovery phrase or from another signed-in device does not use it.

## ai: the model host

**What it does.** [`ai/`](gh:ai/) is a FastAPI service that runs the models:

| Route | Purpose |
| --- | --- |
| `/embed` | Sentence embeddings for the assistant's search index (default `all-MiniLM-L6-v2`, 384 dimensions) |
| `/chat`, `/chat/stream` | A grounded answer over the excerpts the API sends |
| `/transcribe` | Speech to text with Whisper, for voice logging |
| `/voice-intent` | Turns a spoken sentence into a structured logging hint |
| `/food-estimate` | Names the foods in a meal photo (needs a vision model) |
| `/extract-entities`, `/extract-appointments` | Proposals from document or email text, which the user confirms |
| `/ocr` | Forwards page images to a configured vision OCR endpoint |
| `/explain-record` | Plain-language record explanations |

**Why it is separate.** Machine-learning dependencies are large and change often. Keeping them in
their own image keeps the API image small and lets the model host be scaled or moved to a GPU on
its own. More importantly, it sits on `ai_internal`, so it has no route out. The service stores
nothing. The API decrypts inside its crypto boundary and sends only the minimum text, such as the
chunks to embed or the excerpts for one answer.

**How it is called.** The API and worker call `DM_AI_SERVICE_URL` (`http://ai:8001` in compose).
The chat provider is set in the `ai` service's own environment (`DM_AI_CHAT_PROVIDER`,
`DM_AI_CHAT_BASE_URL`, `DM_AI_CHAT_MODEL`), and an operator can switch it from the operator
console. Any API key for a chat provider stays in the `ai` service's environment; it is never
stored in the database or sent by the API. The `ai` service itself sends each request to the
provider, so sending excerpts to a provider outside the deployment needs a network route out for
`ai`, which the shipped Compose file does not give it, and `DM_AI_EXTERNAL_ENABLED=true` for a
provider chosen in the console ([AI and data egress](../security/ai-and-data-egress.md)).

**Without it.** The product keeps working with less. With no AI service configured, the API uses
a deterministic stub embedder, and the assistant answers with the most relevant excerpts instead
of a generated answer. Server-side voice transcription is unavailable; browsers that support it
can transcribe on the device if the web app is given a model URL. Meal-photo estimation needs a
vision model and is off by default. See
[turn on the AI features](../../how-to/self-hosting/enable-ai-features.md) and
[ADR-0018](/adr/0018-ai-runs-inside-the-deployment).

## ollama: the local language model

**What it does.** `ollama` serves an OpenAI-compatible API on port 11434, and the `ai` service
sends chat and vision requests to it. The compose default model is `llama3.2:3b`.

**Why it is separate.** It receives record excerpts to answer questions, so it sits on
`ai_internal` with no internet access. That means it cannot download models itself. The one-shot
`ollama-pull` service, behind the `setup` profile, is the only part of the AI stack allowed to
reach the internet, and it never sees health data:

```bash
docker compose --profile setup run --rm ollama-pull
```

**Without it.** In the compose file, the `ai` service waits for `ollama` to be healthy before it
starts. An install without a local LLM sets `DM_AI_CHAT_PROVIDER=extractive` (the `ai` service's
own default, which needs no model) and drops that dependency. Embeddings and transcription do
not use `ollama`.

## clamav: the virus scanner

**What it does.** A local ClamAV daemon. The API and worker stream each uploaded file's decrypted
bytes to it over clamd's INSTREAM protocol on port 3310. No file leaves the deployment.

**Why it is separate.** The scanner's signature database is large and updated continuously, and
the daemon is a standard third-party image. It runs behind the `scan` profile, so a plain
`docker compose up` does not start it. It has no route out: `clamav-update`, a second container
that never sees a file, downloads new signatures into the volume the daemon reads.

**How it is called.** Set `DM_CLAMAV_HOST=clamav` and start the profile. Uploads are stored
first and answered at once, with the file marked `pending`; the worker scans it afterwards and
marks it `clean` or `blocked`. A blocked file is deleted and left as a tombstone. Every route that
serves file bytes refuses a file that is not `clean`. A `not_scanned` file is served only while
no scanner is configured; once `DM_CLAMAV_HOST` is set, it is refused until a rescan marks it clean
([background jobs](background-jobs.md#durable-rows-not-durable-messages),
[files and scanning](../security/files-and-scanning.md)).

**Without it.** With no `DM_CLAMAV_HOST`, uploads are stored and marked `not_scanned`, and they
are served as before. If a configured scanner is unreachable, stored files stay `pending` and are
retried; nothing is skipped. A stored file whose scan hits ClamAV's size limits is blocked.
Files read during the request, such as measurement imports, follow their own rule
([files read during the request](../security/files-and-scanning.md#files-read-during-the-request)).
Forwarded email is always
refused when a configured scanner cannot check it. See [turn on malware scanning](../../how-to/self-hosting/enable-malware-scanning.md).

## The parser runner

**What it does.** [`parser_runner/`](gh:parser_runner/) parses untrusted files: document text
extraction and OCR, upload preparation (for example checking a protected PDF or ZIP), GPS route
and health-file imports, candidate readings from a lab report, voice parsing, image sanitising
and DICOM previews. The closed list of operations is `Operation` in
[`parser_runner/contract.py`](gh:parser_runner/contract.py).

**Why it is separate.** Parsers for PDF, images, ZIP and DICOM are the code most exposed to
hostile input. The runner is a private broker that holds none of the API's or worker's secrets,
and it runs in one of two ways ([ADR-0047](/adr/0047-restricted-parser-runner),
[ADR-0068](/adr/0068-single-machine-parser-sidecar)):

- **On its own Linux host.** For each job it starts a fresh container from a digest-verified
  image, with user namespaces remapped, no network, a read-only filesystem, no capabilities, and
  fixed limits on memory, processes and CPU. The API and worker hold no container engine socket.
- **As a sidecar on the same machine.** `compose.selfhost.yml` runs it as the `parser-runner`
  service with `DM_PARSER_RUNTIME=process`: a non-root container with a read-only filesystem, no
  capabilities, no new privileges, a process cap, and a network with no route out that only the
  API and worker share. Each job runs in a fresh child process with a stripped environment, its
  own scratch directory and resource limits, and the directory is removed when the job ends.

Either way a parser exploit lands somewhere with nothing worth taking and no way out.

**How it is called.** [`app/services/parser_client.py`](gh:app/services/parser_client.py)
connects to `DM_PARSER_RUNNER_URL` with the bearer token `DM_PARSER_RUNNER_TOKEN` (at least 32
characters). A job is a reservation: the client reserves a slot, sends the file parts, reads one
bounded result and closes the reservation. Each job carries the family ID and fixed limits on
input size and wall time.

**Without it.** There is no in-process fallback; that is deliberate. `DM_PARSER_SANDBOX` is on by
default. `compose.selfhost.yml` starts the sidecar and points `DM_PARSER_RUNNER_URL` at it; the
development file, `docker-compose.yml`, does not, so `DM_PARSER_RUNNER_URL` stays empty there. On
such an install, every operation that needs the parser is refused with a retryable 503
`parser_unavailable`. Setting `DM_PARSER_SANDBOX=false` turns every runner operation off, and
moves the Email in parsing described below into the calling process. See
[ADR-0047](/adr/0047-restricted-parser-runner).

:::note
One parser still runs beside the API and worker: Email in splits an incoming MIME message, and
parses calendar invites, in a resource-limited child process with a stripped environment that
holds no `DM_*` secrets. A failed child never falls back to parsing in the parent process. Only
`DM_PARSER_SANDBOX=false` moves that work into a thread inside the API or worker process.
:::

## The restore runner

**What it does.** [`restore_runner/`](gh:restore_runner/) is a small, standard-library-only
container that checks a backup file before a restore writes any of it. It reads the archive in
bounded frames over standard input and output, lists its members, decodes them within fixed
budgets and checks that the records form a consistent graph. It has no credentials, no
database, no network and no access to the recovery phrase.

**Why it is separate.** A backup file comes from outside the running system and could be damaged
or crafted. Checking it in a disposable container, with limits on wall time, CPU, memory and
processes, means a malformed file fails there rather than in a process that holds keys and a
database connection.

**How it is called.** Restore is an operator action, `python -m app.cli restore`. The CLI
([`app/backup/runner.py`](gh:app/backup/runner.py)) streams the backup to the runner and spools
the validated result to a private directory. Only then does it decrypt with the recovery phrase
and write to the database. On a Compose install the `restore` job reaches the `restore-runner`
service, which has no network and serves one restore over a Unix socket before it exits
([ADR-0072](/adr/0072-compose-restore-runner)). Elsewhere the CLI starts a fresh container from
the image named by `DM_RESTORE_RUNNER_IMAGE` on an engine of its own.

**Without it.** A restore refuses with `runner_unavailable`. There is no unchecked path. See
[back up and restore](../../how-to/self-hosting/back-up-and-restore.md).
