---
title: "ADR-0002: PostgreSQL with pgvector, Redis, and an arq worker"
sidebar_label: "0002: PostgreSQL, Redis, arq"
sidebar_position: 2
sidebar_custom_props:
  area: "Platform and architecture"
description: "Why PostgreSQL, Redis and an arq worker hold the data and run background work, and why pgvector is now a leftover."
---

# ADR-0002: PostgreSQL with pgvector, Redis, and an arq worker

- **Status:** Accepted
- **Date:** 2026-06-29
- **Deciders:** Project maintainers

## Context

The backend ([ADR-0001](/adr/0001-api-first-fastapi-backend)) needed somewhere to store data,
a way to run work outside a request, and a way to tell open clients that something changed.
The first commit's `docker-compose.yml` already answered all three: a `db` service on the
`pgvector/pgvector:pg16` image, a `redis` service on `redis:7-alpine`, and a `worker` service
running `arq app.worker.main.WorkerSettings` beside the `api`.

The workload at that time:

- **Relational data with many small encrypted fields.** Families, people, records,
  measurements, events and documents, linked by foreign keys, with Tier-0 columns for
  filtering and Tier-1/2 ciphertext in binary columns
  ([ADR-0006](/adr/0006-data-tiers-and-processing-opt-out)).
- **Search and retrieval.** Trigram indexes (`pg_trgm`) for catalogues and names, and a
  pgvector `vector` column holding embeddings for the retrieval-augmented assistant.
- **Background work.** A RAG indexer that re-embeds changed records, nightly jobs, reminder
  ticks, connector syncs and audit-log retention. The worker's own docstring says every job
  that touches medical content goes through the crypto boundary.
- **Live updates.** A small "this resource changed" event per family, fanned out to every
  API process so connected clients can refetch.

## Options considered

### PostgreSQL, Redis and an asyncio worker (chosen)

PostgreSQL gives transactions, foreign keys, partial and composite indexes, `pg_trgm`, row
locks with `SKIP LOCKED`, and advisory locks, all of which the code now uses. The pgvector
image added a vector type without another service. Redis serves three jobs with one
component: the arq job queue, pub/sub for live updates, and counters for rate limits. arq is
asyncio-native, so worker jobs reuse the same async SQLAlchemy sessions and service functions
as the API.

### SQLite only

One file, no database server, the easiest self-hosting story. It does not handle many
concurrent writers from several API and worker processes, and it has no advisory locks or
vector type. The test harness does run most of the suite on in-memory SQLite, which keeps
tests fast, with a separate lane for behaviour that needs a real PostgreSQL.

### PostgreSQL plus a dedicated vector database

A separate vector store (Qdrant, Weaviate and similar) would scale retrieval further. It would
also be one more service holding data derived from medical text, outside the database's
backup and transaction boundary.

### Celery or RQ, or a queue inside PostgreSQL

Celery and RQ are synchronous by default and would need a second way of talking to the
database. A PostgreSQL-backed queue avoids Redis for jobs, but Redis was still wanted for
pub/sub and rate limiting.

## Decision

We use **PostgreSQL** (the pgvector image) as the only system of record, **Redis** as the job
queue, pub/sub backplane and rate-limit store, and an **arq worker** process for queued and
scheduled jobs. Redis holds no system-of-record data: losing it loses queued work and live
events, not health data.

## Consequences

- **One database to back up.** Everything a family owns is in PostgreSQL, which is what the
  backup and export formats read ([ADR-0013](/adr/0013-backup-and-export-are-first-class)).
- **PostgreSQL features carry the crypto design.** Per-family advisory transaction locks
  keep key rotation, measurement compaction and writers from interleaving
  ([ADR-0026](/adr/0026-measurement-compaction)), and `FOR UPDATE SKIP LOCKED` lets the
  compactor claim work safely. These do not exist on SQLite, so the tests that prove them run
  only in the PostgreSQL lane.
- **The vector type outlived its use.** On 2026-07-07 migration 0100 dropped the plaintext
  embedding column and its HNSW (approximate-nearest-neighbour) index, because a plaintext
  vector next to encrypted text leaks that text
  ([ADR-0025](/adr/0025-envelope-v2-and-encrypted-vectors)). Since then embeddings are stored
  encrypted and ranked in memory, with no ANN index. The deployment still uses the pgvector
  image and the migrations still create the `vector` extension, but these are leftovers: no
  current table has a `vector` column and no query uses pgvector.
- **Redis is a trust boundary.** Anyone who can write to Redis can enqueue a registered job.
  Job payloads use a JSON-only codec so that a Redis writer cannot get code execution through
  pickle, and in Docker Compose PostgreSQL and Redis sit on an internal network that only the
  API and worker can reach. A Redis outage stops the worker; the API's dispatcher falls back
  to running some work inline.
- **The worker is the place for slow work.** It now runs dozens of cron jobs (erasure
  sweeps, reminders, measurement compaction, connector syncs and more) as audited worker
  principals ([ADR-0008](/adr/0008-one-audited-plaintext-boundary)).
- **Revisit if** a single PostgreSQL instance can no longer hold the largest installations,
  or if encrypted vector search needs an index that PostgreSQL cannot provide.

## Where it lives

- [`docker-compose.yml`](gh:docker-compose.yml): the `db`, `redis`, `api` and `worker`
  services and the internal data network
- [`app/db.py`](gh:app/db.py): the async engine and sessions
- [`app/worker/main.py`](gh:app/worker/main.py): `WorkerSettings`, the job functions and the
  cron schedule
- [`app/tasks.py`](gh:app/tasks.py): the dispatcher that enqueues jobs
- [`app/job_serialization.py`](gh:app/job_serialization.py): the JSON-only job codec
- [`app/realtime.py`](gh:app/realtime.py): change events over Redis pub/sub
- [`app/security/locks.py`](gh:app/security/locks.py): per-family advisory locks
- [`tests/conftest.py`](gh:tests/conftest.py): the SQLite test harness
