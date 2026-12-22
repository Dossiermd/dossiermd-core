---
title: "Services, ports and networks"
sidebar_label: "Services and ports"
sidebar_position: 3
description: "Every service in docker-compose.yml and compose.selfhost.yml, the ports it publishes, the networks it joins and the volumes it keeps."
---

# Services, ports and networks

This page describes the development Docker Compose stack in [`docker-compose.yml`](gh:docker-compose.yml): each service, what it runs, which ports it publishes, which networks and volumes it uses, and which services are optional. It is for self-hosters planning an installation and for anyone checking how the stack is isolated. To install and run the stack, see [Install DossierMD on a server](../how-to/self-hosting/install-on-a-server.md). For why the services are split this way, see [Sidecars and isolated runners](../explanation/architecture/sidecars.md).

The [system map](../explanation/architecture/overview.md#the-system-on-one-map) draws these services, their connections and networks, and [Outbound connections from the server](../explanation/architecture/outbound-connections.mdx) lists everything they can send out.

The production file, [`compose.selfhost.yml`](gh:compose.selfhost.yml), runs the same services with a few differences; [The production file](#the-production-file) lists them.

## Port block

The project uses these ports on the host. Only the first three come from the Compose file, which publishes them on `127.0.0.1` only.

| Port | What listens | Started by |
| --- | --- | --- |
| 7400 | API (`api` container port 8000) | `docker compose up` |
| 7401 | Patient web app, built and served by `edge` (or the Vite dev server with the `dev` profile) | `docker compose up` |
| 7402 | Operator console, built and served by `edge` (or the Vite dev server with the `dev` profile) | `docker compose up` |
| 7404 | Offline archive viewer dev server | `npm run dev:viewer` |
| 7405 | Storybook for the web components | `npm run storybook` in `web/` |
| 7406 | This documentation site | `npm run dev` in `devdocs/` |

Compose publishes the three ports on `127.0.0.1` only, so no other device reaches them.
[Keep your installation private](../how-to/self-hosting/keep-your-installation-private.md)
explains how other devices reach a real installation.

No other service publishes a port. The database, Redis, the key service, the recovery service, the AI sidecar, the local model host and ClamAV are reachable only from other containers.

## Services

| Service | Image or build | Purpose | Published port | Networks | Optional |
| --- | --- | --- | --- | --- | --- |
| `db` | `pgvector/pgvector:pg16-bookworm` | PostgreSQL 16 (the pgvector extension is installed but unused) | none | `data_internal` | no |
| `redis` | `redis:7-alpine` | Job queue, real-time events and rate limits | none | `data_internal` | no |
| `kms` | built from [`kms/`](gh:kms/) | Key service: holds the master key. It wraps legacy families' keys and the server's own secrets, and issues the short-lived keys that zero-standing-key families' grants and job tickets are sealed to | none | `kms_internal` | yes (see below) |
| `recovery-hsm` | built from [`recovery_hsm/Dockerfile`](gh:recovery_hsm/Dockerfile) | Recovery service for the 72-hour recovery escrow and emergency release, on port 8003 | none | `recovery_hsm_internal`, `recovery_cancel_internal`, `recovery_hsm_egress` | no |
| `ollama` | `ollama/ollama:0.31.1` | Local language-model host with an OpenAI-compatible API on port 11434 | none | `ai_internal` | yes |
| `ai` | built from [`ai/Dockerfile`](gh:ai/Dockerfile) | Embeddings, grounded chat, speech-to-text and the OCR router, on port 8001 | none | `ai_internal` | yes |
| `api` | built from the root [`Dockerfile`](gh:Dockerfile) | The FastAPI backend (`uvicorn app.main:app`) | 127.0.0.1:7400 → 8000 | `default`, `ai_internal`, `data_internal`, `kms_internal`, `recovery_hsm_internal`, `scan_internal` | no |
| `worker` | the same image as `api` | The arq background worker (`arq app.worker.main.WorkerSettings`) | none | `default`, `ai_internal`, `data_internal`, `kms_internal`, `recovery_hsm_internal`, `scan_internal` | no |
| `edge` | built from the root [`Dockerfile`](gh:Dockerfile), target `edge` | Caddy serving the built web app and operator console with their browser security headers, and passing `/api` to the API | 127.0.0.1:7401, 127.0.0.1:7402 | `default`, `recovery_cancel_internal` | no |
| `web` | `node:24-alpine` | Patient web app, run as a Vite dev server from `./web` | 127.0.0.1:7401 | `default`, `recovery_cancel_internal` | yes, profile `dev` |
| `admin` | `node:24-alpine` | Operator console, run as a Vite dev server from `./admin` | 127.0.0.1:7402 | `default` | yes, profile `dev` |
| `clamav` | `clamav/clamav:1.4` | Local ClamAV daemon for upload scanning | none | `scan_internal` | yes, profile `scan` |
| `clamav-update` | `clamav/clamav:1.4` | The scanner's signature updater (`freshclam`) | none | `default` | yes, profile `scan` |
| `ollama-pull` | `ollama/ollama:0.31.1` | One-shot job that downloads the chat model (and the vision model, if set) | none | `default` | yes, profile `setup` |

Every image the Compose file pulls is pinned by digest, so a re-pointed tag cannot change what runs. `kms`, `recovery-hsm`, `ai`, `api`, `worker` and `edge` are built locally from the repository.

### `db`

PostgreSQL 16. The image is `pgvector/pgvector` and the baseline migration enables the `vector` extension, but nothing uses it: since an earlier migration the assistant's embeddings are stored encrypted and ranked in memory. The user, password and database are all `dossiermd`. Data lives in the `pgdata` volume. The health check runs `pg_isready`. The API and worker reach it as `db:5432`.

### `redis`

Redis 7. It carries the arq job queue, the real-time change events behind the live-update stream, and the rate limiters. Nothing is persisted to a volume. The API and worker reach it as `redis:6379`.

### `kms`

The key service from [`kms/main.py`](gh:kms/main.py). It holds `DM_MASTER_KEY` so that the API and worker processes never do, and answers requests on port 8002 from callers that present a token. With `DM_TNO_MODE=enforce` it refuses to wrap or unwrap a family's data key; see [The key service](../explanation/architecture/sidecars.md#kms-the-key-service). The API and worker present different tokens, and the API has a third, separate token for its readiness probe. It runs with the same read-only, no-capabilities hardening as `api` and `worker`. The service counts unwraps, raises `kms.alert` log lines for unusual patterns and canary units, and refuses requests over its rate limit. Its settings are listed in [Configuration settings](./configuration.md#key-service-sidecar).

Compose always runs the API and worker with `DM_KMS_BACKEND=service` and blanks `DM_MASTER_KEY` in their environment, whatever `.env` says. The `api` and `worker` dependency on `kms` is marked `required: false`, so an installation that switches to the `local` or `vault` backend in a `docker-compose.override.yml` can run without this container. See [Keep the master key in the KMS sidecar](../how-to/self-hosting/run-the-kms-sidecar.md) and [ADR-0032](/adr/0032-kms-sidecar).

### `recovery-hsm`

The recovery service from [`recovery_hsm/main.py`](gh:recovery_hsm/main.py). It holds the private key of the [72-hour recovery escrow](../explanation/security/encryption-model.md#zero-standing-key-families) and its own timers, in a SQLite file on the `recovery-hsm-data` volume, and sends its own warning emails over SMTP. The API and worker reach it as `http://recovery-hsm:8003` and are given its token but not its seed. The feature stays off until the API has `DM_RECOVERY_HSM_TOKEN` and real outgoing email is configured; see [Recovery service](./configuration.md#72-hour-recovery-service). The container runs with the same hardening as `api`.

### `ollama` and `ai`

`ollama` hosts the local language model. Models persist in the `ollama_models` volume. `ollama` has no internet access, so models are downloaded by the `ollama-pull` job instead.

`ai` is the model sidecar from [`ai/main.py`](gh:ai/main.py). Compose configures it to use `sentence-transformers/all-MiniLM-L6-v2` for embeddings, `llama3.2:3b` through `ollama` for chat, and `large-v3-turbo` for local speech-to-text. The embedding and speech models are downloaded when the image is built, and the image then runs with Hugging Face offline mode on. The API reaches it as `http://ai:8001`. If it is absent or unreachable, assistant questions fall back to stub query embeddings and extractive answers, and indexing jobs fail and retry later instead of storing stub vectors. See [Turn on the AI features](../how-to/self-hosting/enable-ai-features.md).

`ai` depends on `ollama` being healthy, so a plain `docker compose up` starts both.

`ai` decodes untrusted audio and images, so it runs read-only like `api`, with all Linux capabilities dropped and `no-new-privileges` set; its one writable path is a 64 MB `/tmp`. It checks every provider address it connects to itself as well: a public address only with `DM_AI_EXTERNAL_ENABLED=true`, which Compose passes it from `.env`, and never a link-local, metadata or reserved one.

### `api`

The backend. It reads `.env` through `env_file`, and Compose then overrides these values in its environment:

- the key-service settings (`DM_KMS_BACKEND=service`, `DM_KMS_SERVICE_URL=http://kms:8002`, the API's token and probe token), with `DM_MASTER_KEY` and the key service's own settings set to empty
- `DM_DATABASE_URL`, `DM_REDIS_URL` and `DM_AI_SERVICE_URL` pointing at the other containers
- `DM_EMBEDDING_BACKEND=remote`, `DM_DB_ROLE=api`, a pool of 10 plus 10 overflow connections, and `DM_API_WORKERS=2`
- `DM_TRUSTED_PROXY_PEERS`. `DM_CLIENT_IP_MODE` comes from `.env` only, with no default, so production refuses to start until you choose it
- the session and origin settings from the shared `x-auth-env` block. Its `DM_SESSION_MODE` defaults to `prepare`, and the web app and the operator console can sign in only with `enforce`; see [Sign-in, sessions and passkeys](./configuration.md#sign-in-sessions-and-passkeys)

The container runs read-only, with all Linux capabilities dropped and `no-new-privileges` set. Its writable paths are the `erasure-ledger` volume and the disk-backed `/tmp` in `api-tmp`, where large uploads and archives spool. The health check calls `/readyz`, which succeeds only when the app is serving, can reach the database, has no unfinished restore replay, and is authorised by the key service.

### `worker`

The same image as `api`, started with `arq app.worker.main.WorkerSettings`. It runs queued jobs (document parsing, re-indexing, hereditary sharing, malware scans, health-integration syncs, archive and backup builds) and the scheduled jobs (reminders, retention, compaction, rollups, erasure). It gets the same networks and overrides as `api`, with these differences: it presents the worker's key-service token, it never holds the readiness-probe token, it uses a smaller pool (5 plus 5), and its client-IP mode is `unverified_proxy`. Its `/tmp` is the `worker-tmp` volume, used for multi-gigabyte catalogue downloads.

### `edge`

A Caddy image holding the built web app and operator console, the same image `compose.selfhost.yml` runs. In this file it listens on `:7401` and `:7402` over plain HTTP and sends the browser security headers, including the Content Security Policy, that a real installation sends. It forwards `/api` to `api:8000` and `/recovery-hsm/public/` to the recovery service. Rebuild it with `docker compose up --build edge` to see a front-end change; for live reload use `web` and `admin` instead.

### `web` and `admin`

Started only with the `dev` profile, in place of `edge`: stop the edge first (`docker compose stop edge`), because they publish the same ports. Each runs `npm ci --ignore-scripts` (the lock file exactly, with no package install scripts) and then a Vite dev server inside `node:24-alpine`, with no Linux capabilities, with the source directory bind-mounted and `node_modules` kept in a named volume. `web` and `admin` set `VITE_API_URL=/api` and proxy `/api` to `DM_API_PROXY_TARGET=http://api:8000`, so the browser talks only to port 7401 or 7402. Both also mount [`shared/`](gh:shared/), the shared UI package. The operator console is a separate app with its own sign-in realm; see [The operator console](../explanation/architecture/operator-console.md).

:::warning
These are development servers. They send none of the security headers, such as the Content Security Policy, that a public installation needs. For a real installation, serve built apps behind a reverse proxy; see [Browser and HTTP hardening](../explanation/security/web-hardening.md).
:::

### `clamav`

A local ClamAV daemon, started only with `docker compose --profile scan up`. The worker streams each stored upload to it on port 3310, and the API streams files it parses on the spot; no file leaves the deployment. The container overrides `clamd.conf` with 50 MB stream and file limits and a 100 MB scan limit. It sits only on `scan_internal`, so it has no route out, and it runs with five Linux capabilities, the ones its start script needs to drop to the `clamav` user. Signatures live in the `clamav_db` volume. The image carries a signature database; loading it takes time, so the health check allows a 120-second start period. Scanning stays off until `DM_CLAMAV_HOST=clamav` is set. See [Turn on malware scanning](../how-to/self-hosting/enable-malware-scanning.md).

### `clamav-update`

The scanner's signature updater, started with the `scan` profile. It runs `freshclam` as the `clamav` user with no Linux capabilities and a read-only root filesystem, checks the ClamAV mirrors twelve times a day and writes new signatures to the `clamav_db` volume. `clamav` reloads them within ten minutes. It never sees a file. Check it with `docker compose logs clamav-update`.

### `ollama-pull`

A one-shot helper, run with `docker compose --profile setup run --rm ollama-pull`. It starts a temporary Ollama server on the `ollama_models` volume and pulls `llama3.2:3b`, plus `DM_AI_VISION_MODEL` when that is set. It is the only model-related container with internet access, and it never sees health data. Run it again when you change the chat or vision model.

### `restore-runner`

Started with the `restore` profile, only when the `restore` job runs. It checks an untrusted backup file before a restore writes any of it ([`restore_runner/`](gh:restore_runner/)). It has no network at all, no environment, no keys and no database, runs read-only as a non-root user with all capabilities dropped, and is capped at one CPU, 2.5 GiB of memory with no swap and 32 processes. It serves one connection on a Unix socket in the `restore-socket` volume, then exits, which ends every process in the container. See [ADR-0072](/adr/0072-compose-restore-runner).

### `restore`

A one-shot job, run with `docker compose --profile restore run --rm restore --in /restore/<file>`. It is the worker's container running `python -m app.cli restore`, with the backup folder (`DM_RESTORE_DIR`, default `./restore`) mounted read-only at `/restore` and a disk-backed spool in an unnamed volume that `run --rm` removes with the job. See [Back up and restore](../how-to/self-hosting/back-up-and-restore.md#restore-a-family-from-an-encrypted-backup).

### Not in the Compose file

- **Parser runner.** The restricted document parser ([`parser_runner/`](gh:parser_runner/)) is not in `docker-compose.yml`. With `DM_PARSER_RUNNER_URL` empty, the API has no runner to call, so document text extraction is unavailable. `compose.selfhost.yml` runs it as the `parser-runner` sidecar. See [Uploaded files, parsing and malware scanning](../explanation/security/files-and-scanning.md).

## Networks

Six of the eight networks are Docker `internal` networks. Docker gives an internal network no route to the outside world, so a container that joins only internal networks cannot reach the internet, whatever the application does.

| Network | Internal | Members | What it isolates |
| --- | --- | --- | --- |
| `default` | no | `api`, `worker`, `edge`, `web`, `admin`, `clamav-update`, `ollama-pull` | Ordinary bridge network with internet access, for services that call out: SMTP, OAuth health providers, catalogue downloads, model pulls |
| `data_internal` | yes | `db`, `redis`, `api`, `worker` | Database and queue access. Only the API and worker can reach PostgreSQL and Redis; the frontends, scanner, model host and key service cannot |
| `ai_internal` | yes | `ollama`, `ai`, `api`, `worker` | Inference. `ai` and `ollama` receive decrypted text, record excerpts and audio, and they join no other network, so they have no internet access |
| `kms_internal` | yes | `kms`, `api`, `worker` | Key requests. Only the API and worker can ask the key service for keys; the model containers cannot reach it |
| `recovery_hsm_internal` | yes | `recovery-hsm`, `api`, `worker` | Recovery requests. Only the API and worker can call the recovery service |
| `recovery_cancel_internal` | yes | `recovery-hsm`, `edge`, `web` | The cancel links in the recovery service's emails. The web server forwards only `/recovery-hsm/public/` to it |
| `scan_internal` | yes | `clamav`, `api`, `worker` | Malware scanning. `clamav` receives decrypted files and joins no other network |
| `recovery_hsm_egress` | no | `recovery-hsm` | The recovery service's own SMTP connection. It publishes no port |

The diagram shows which services share the first three internal networks. The API and worker are the only services on all three, and they also join `recovery_hsm_internal`.

```mermaid
flowchart LR
  api["api"] --- data["data_internal"]
  worker["worker"] --- data
  data --- db[("db")]
  data --- redis[("redis")]
  api --- ainet["ai_internal"]
  worker --- ainet
  ainet --- ai["ai"]
  ainet --- ollama["ollama"]
  api --- kmsnet["kms_internal"]
  worker --- kmsnet
  kmsnet --- kms["kms"]
```

The second diagram shows the published entry points. A browser reaches the web app and the operator console through `edge`, which forwards `/api` requests to the API over the default network.

```mermaid
flowchart LR
  browser["Browser"] -->|"7401, 7402"| edge["edge"]
  browser -->|7400| api["api"]
  edge -->|"/api"| api
  api --> clamav["clamav (optional)"]
  api --> internet["Internet services"]
```

## Volumes

| Volume | Used by | Holds |
| --- | --- | --- |
| `pgdata` | `db` | The PostgreSQL data directory |
| `recovery-hsm-data` | `recovery-hsm` | The recovery service's SQLite file of holds and timers |
| `erasure-ledger` | `api`, `worker` | The off-database erasure ledger mirror (`DM_ERASURE_LEDGER_DIR`). Keep it out of database rollbacks; see [Backups, restore and erasure](../explanation/security/backup-and-erasure-safeguards.md) |
| `api-tmp` | `api` | Disk-backed `/tmp` for spooled uploads and archives |
| `worker-tmp` | `worker` | Disk-backed `/tmp` for bulk catalogue imports |
| `ollama_models` | `ollama`, `ollama-pull` | Downloaded language models |
| `restore-socket` | `restore-runner`, `restore` | The restore runner's socket, in memory (64 KiB) |
| `clamav_db` | `clamav` | Virus signature database |
| `edge_data`, `edge_config` | `edge` | Caddy's state |
| `web_node_modules`, `admin_node_modules` | the frontend dev servers | Installed npm packages |

With `DM_BLOB_BACKEND=fs`, encrypted files live under `DM_BLOB_FS_ROOT`, which the Compose file does not mount. Add a volume for it and include it in your filesystem backups.

## Start order and health checks

`api` and `worker` wait for `db` and `redis` to report healthy, and for `kms` when it is present. `ai` waits for `ollama`. `edge`, `web` and `admin` wait for `api` to start, without a health condition. No service has a restart policy, so a container that exits stays stopped until you start it again.

| Service | Health check |
| --- | --- |
| `db` | `pg_isready -U dossiermd` every 5 s |
| `redis` | `redis-cli ping` every 5 s |
| `kms` | `GET http://localhost:8002/health` every 15 s |
| `recovery-hsm` | `GET http://localhost:8003/health` every 15 s, 10 s start period |
| `ai` | `GET http://localhost:8001/health` every 15 s, 40 s start period |
| `ollama` | `ollama list` every 15 s |
| `api` | `GET http://localhost:8000/readyz` every 10 s, 30 s start period |
| `clamav` | `clamdcheck.sh` every 30 s, 120 s start period |

## The production file

[`compose.selfhost.yml`](gh:compose.selfhost.yml) is the file [Install DossierMD on a server](../how-to/self-hosting/install-on-a-server.md) uses. It differs from the development file in these ways:

- **Only `edge` publishes ports**: 80 and 443 for the web app, on `DM_EDGE_BIND` (every interface by default), and 7402 for the operator console, on `DM_ADMIN_BIND` (`127.0.0.1` by default). It takes its site addresses from `DM_APP_HOST` and `DM_ADMIN_HOST` and gets certificates for them automatically. The API publishes nothing, and there are no `web` or `admin` dev servers.
- **`parser-runner`** reads uploaded files. It runs the broker with `DM_PARSER_RUNTIME=process` as user 10001, read-only, with no capabilities, no new privileges, a 128-process cap and a 5 GB memory cap. Its only network is `parser_internal`, an internal network it shares with `api` and `worker`, so it can reach neither the database, the key service nor the internet. See [ADR-0068](/adr/0068-single-machine-parser-sidecar).
- **`migrate`** is a one-shot job that applies the database migrations. `api` and `worker` start only after it succeeds.
- **Optional services are profiles**: `ai` (`ai` and `ollama`), `scan` (`clamav` and `clamav-update`), `recovery` (`recovery-hsm`) and `setup` (`ollama-pull`). Name the ones you want in `COMPOSE_PROFILES`.
- **Every long-running service has `restart: unless-stopped`**, so the stack comes back after a reboot.
- **Every long-running service has a health check** except `clamav-update`. Besides the checks above, `parser-runner` opens a connection to its port 8004 every 15 s; `worker` checks every 30 s that its Redis key `dossiermd:worker:heartbeat:<container id>` exists, which it rewrites every 20 s once start-up has finished and which lapses after 90 s (start-up may take up to 10 minutes when it replays an unfinished restore); and `edge` asks Caddy's admin endpoint, `http://127.0.0.1:2019/config/` inside the container, every 30 s. Setting `admin off` in `DM_EDGE_GLOBAL_OPTIONS` turns that endpoint off and the edge reads as unhealthy.
- **Every service's log is rotated**: the `json-file` driver keeps five files of 10 MB.
- **Images come from `DM_IMAGE_*` settings**, for example `DM_IMAGE_API` and `DM_IMAGE_EDGE`. Each one left empty is built from the checkout.
- The `edge` volumes are `caddy_data` (certificates) and `caddy_config`.

## Related pages

- [Configuration settings](./configuration.md): every `DM_*` setting, including the ones Compose overrides
- [Architecture overview](../explanation/architecture/overview.md): how the services fit together
- [Repository layout](./repository-layout.md): where each service's code lives
- [Size your server](../how-to/self-hosting/size-your-server.md): what each service needs in memory, CPU and disk
