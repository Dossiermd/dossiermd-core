# Architecture: agentic / background processing

The deliberate trade-off (see `SECURITY.md`): a server can't process data it
can't read, so decryption is kept **narrow, per-family, and audited** rather
than making the host blind.

- **`app/worker/main.py`** — ARQ worker: queued jobs (`reindex_family_job`,
  `propagate_record_job`, `parse_document_job`) and cron (`nightly_reindex`).
  This is where new background/agentic jobs go.
- **`app/tasks.py`** — the dispatch seam between request handlers and background
  work. Both dispatchers stage follow-up intents in the producer's transaction;
  only a successful root commit makes them eligible. The transaction owner calls
  `commit_and_run_followups` to commit and drain them: `ArqDispatcher` enqueues to
  ARQ; `InlineDispatcher` (tests, or when Redis is down) and enqueue fallbacks run
  in fresh Sessions — except a document parse: a failed ARQ wake leaves its durable
  `ai_jobs` row for `ai_queue_sweep` and never parses in the request. Every parse
  producer goes through `document_preparation.enqueue_document_parse` (one row per
  document content version, unique `dedup_key`); `/reparse` never uses the dispatcher and
  previews read stored extraction only (409 `extraction_not_ready` when there is none).
  A plain `session.commit()` does not drain follow-ups, and
  queue delays are not the commit fence. Rollback discards its scoped intents.
  Chosen at startup in `main.py` lifespan
  (graceful fallback to inline); injected via `deps.get_dispatcher`. Hereditary
  propagation goes through this — the API enqueues, the worker runs the fan-out.
  The lifespan logs the Redis DSN as `host:port/db` only (`_redis_label`), never with its
  userinfo/password, and on shutdown drains spawned mail (`drain_spawned_emails`) for up
  to `_SHUTDOWN_EMAIL_DRAIN_S` (5 s) before the loop is cancelled. The worker's `on_shutdown`
  does the same.
- **`spawn_email`** (`app/services/email.py`) — best-effort background send for mail a
  request path must not wait on (the SMTP timeout is per socket operation, so an awaited
  send held the response past the client's deadline and the retry duplicated the write).
  Call it AFTER the commit; a failure is logged with its `label` (e.g. the recipient),
  never raised. The sends live only in memory: a hard kill loses one not yet run.
- **`app/services/ai_queue.py`** — the **durable, plan-prioritised queue for AI
  work** (document parsing/OCR today). The `ai_jobs` row commits
  in the same transaction as the work it describes, so a Redis flush can't lose a
  queued parse — the ARQ job (`ai_queue_wake`) is only a wake-up, and the 5-minute
  `ai_queue_sweep` cron re-drains lost wake-ups + requeues crash-orphaned jobs.
  Claiming is `FOR UPDATE SKIP LOCKED` ordered by `(priority, created_at)`;
  priority is stamped at enqueue from the family's billing plan (premium first;
  billing disabled ⇒ same priority for all). New queued AI work should ride this
  (add a kind + `run_ai_job` dispatch), not a bare ARQ job.
- **`app/rag/indexer.py`** — canonical audited-processing example: runs as a
  `worker` principal, opens the crypto boundary, decrypts Tier-1 content, embeds
  **locally**, stores embedding next to re-encrypted chunk. Skips Tier-2. The assistant's
  request calls `refresh_records` first, so a record added or edited by hand is in the
  next answer without a background job.
- **`app/rag/embeddings.py`** — `Embedder` interface; default `StubEmbedder` is
  a deterministic placeholder (no model download, no network). Replace with a
  real *local* model; do not route PHI to an external API unless
  `DM_AI_EXTERNAL_ENABLED` is set (off by default = no PHI egress).
