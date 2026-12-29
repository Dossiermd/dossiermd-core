---
title: "Monitor your installation"
sidebar_label: "Monitor"
sidebar_position: 3.5
description: "What to watch on a self-hosted DossierMD: the health endpoints, the logs and what they never contain, the worker, backups, and disk and database growth."
---

# Monitor your installation

This guide lists the signals a self-hosted DossierMD gives you and how to read each one: two health
endpoints, the container logs, the operator console's **Observability** page, an optional
Prometheus endpoint and your own backup files.

## Health endpoints

The API answers two unauthenticated probes ([`app/api/health.py`](gh:app/api/health.py)). Behind
the proxy from [Install DossierMD on a server](install-on-a-server.md), they are under `/api`.

| Endpoint | Answers `200` when | Use it for |
| --- | --- | --- |
| `/healthz` (also `/health`) | The process is up. It checks nothing else. | Knowing the API process is alive |
| `/readyz` (also `/health/ready`) | The API can serve: it got a database connection, no restore replay is unfinished, and the key service accepted a test wrap | Alerting |

When it is not ready, `/readyz` answers `503` with a reason: `database busy`, `restore replay
incomplete` or `kms unavailable`. [Troubleshooting](troubleshooting.md#checking-health) explains
each one. The key-service and Redis answers are cached for 10 seconds, so a check every minute adds
almost no load.

A `200` answer also carries `redis`, which is `ok` or `degraded`. `degraded` means Redis did not
answer within a second. The API keeps serving without it, so the status code stays `200`, but live
updates stop, background jobs wait or run inside requests, and most rate limits are not enforced.
Alert on the word `degraded` as well if your checker can match text.

It also carries `build`, the commit the API image was built from, or `unknown` when a build from
source did not name one. Use it to [check an upgrade](upgrade.md#6-start-the-new-release).
Anyone who can reach the server can read it. The source is public, so the commit is not a secret,
but it does show who runs an old release: upgrade soon after a security fix.

To be alerted when the installation is down, point an uptime checker that runs somewhere other than
your server at:

```text
https://app.example.com/api/readyz
```

Alert when it answers anything other than `200`. A check from the server itself cannot tell you
that the server is off.

Docker Compose runs its own health checks on every long-running service in `compose.selfhost.yml`
except `clamav-update`, including the `worker` and the `edge`. [Services, ports and
networks](../../reference/services-and-ports.md#the-production-file) lists them. On the
[quick start](quick-start-on-a-server.md), `server` has one check that covers the API and the
worker. To see them:

```bash
docker compose ps
```

Each service with a check shows `(healthy)` when it passes.

## Logs

Read a service's log with `docker compose logs <service>`, for example:

```bash
docker compose logs --since 1h api
```

### What the logs never contain

The API and the worker write their logs through a filter that removes private data before it is
formatted ([`install_private_logging`](gh:app/observability/private_logging.py#install_private_logging)):

- An exception becomes its class name and source locations. No exception message and no
  traceback text is written, because either can quote a password, a token or health data.
- uvicorn's own access log is off. In its place, each request writes one JSON line with the
  method, the route template (such as `/families/{family_id}/records`), the status, the duration
  and a request id. The line holds no full path, query string or client address.
- Database statements are not logged unless `DM_SQL_ECHO=true`, which production refuses.

Every response carries the same request id in its `X-Request-ID` header, so you can match a
failed request in the browser to its log line.

The other side of this: an error in the log tells you where it happened, not why. To find the
cause, reproduce it on a test installation.

With `DM_EMAIL_BACKEND=console`, the API log does hold the full text of every email it would have
sent, including sign-up codes and invitation links. Keep that log as private as the server.

### Lines worth watching for

| Service | Line | Meaning |
| --- | --- | --- |
| `api` | `Insecure production configuration:` | The API refused to start. See [Troubleshooting](troubleshooting.md#insecure-production-configuration). |
| `api`, `worker` | `starting process=` | The build and the newest database migration of the image that started. |
| `api` | `ARQ unavailable (…); running background tasks inline and retrying Redis` | Redis is down. Background work runs inside requests until it is back. |
| `api` | `readiness: KMS probe failed` | The API cannot reach the key service. |
| `kms` | `kms.alert` | The key service saw unusual key use. [Sidecars and isolated runners](../../explanation/architecture/sidecars.md) explains the alerts. |
| `worker` | `job skipped: family keys unavailable` | A background job found no usable ticket for a family and did nothing. This is expected while no member has been active. `GET /admin/observability` counts these per job kind, as `jobs.locked_by_kind`. See [background jobs](../../explanation/architecture/background-jobs.md#jobs-and-family-keys). |
| `worker` | `scan pending too long` | With malware scanning on, files have waited hours for a scan. Check `clamav`. |

### Keep the logs from filling the disk

`compose.selfhost.yml` rotates every service's log: Docker's `json-file` driver keeps at most five
files of 10 MB each, so a service's log never takes more than 50 MB and `docker compose logs`
still reads it. To keep more, or to send the logs to another driver, set a `logging` block for
the service in an override file ([Configure your installation](configure.md#how-dossiermd-reads-settings)
explains how Compose reads one), then run `docker compose up -d`.

## The operator console's Observability page

Sign in to the operator console and open **Observability**. It refreshes every 10 seconds and
shows operational figures only, never health data
([`app/api/observability.py`](gh:app/api/observability.py)):

- requests, the share of `5xx` errors, latency and the slowest routes
- the server errors of the last 7 days, each with a bug report to send
- the API's and the worker's database connection pools
- database health: connections, waits on locks, the longest transaction, cache hit rate,
  database size, and the largest tables with their sizes
- the background queue's depth and Redis memory
- every background job the worker has run, with failures and duration
- history charts of these figures

### Report a server error

**Recent errors** lists every `5xx` answer of the last 7 days, from every API process. Repeats of
one error share one row with a count. An entry holds the route pattern, the status, the error's
class name, the lines of code it came from, the version, the build and the request id. It never holds the
address of the request, an error message or anything a person entered
([`app/observability/recent_errors.py`](gh:app/observability/recent_errors.py)).

1. Select **Report** beside the error.
2. If you know it, write what was happening at the time. Leave out names, health data, passwords
   and your server's address, because issues are public.
3. Read **The whole report**. It is exactly what you send.
4. Select **Open a GitHub issue**. GitHub opens in a new tab with the bug form filled in, and
   nothing is sent until you submit it there. Or select **Copy report** and send the text yourself.

If someone could use the error to reach data that isn't theirs, do not open an issue. Select
**Report it privately** instead.

A `503` means that something the server needs was busy or down. Check that service first.

The list shows up to 50 errors, and keeps crashes before refusals. A person who hung up during an
upload and a network you blocked are not in it.

The list is kept in Redis, so it survives a restart of the API but not the loss of Redis's data.
An error that happens while Redis is down is only in the API's log.

### Where the figures come from

The API figures come from the one API process that answered the page, and they reset when it
restarts. The worker figures come from the snapshot the worker writes to the database every
minute.

## Prometheus metrics

If you already run Prometheus, the worker can serve the main figures to it. The endpoint is off
until you give it a token ([`app/observability/exporter.py`](gh:app/observability/exporter.py)).

:::warning
Never expose this port to the internet. No Compose file publishes it and the web proxy has no
route to it. Keep it that way, and let only your Prometheus server reach it.
:::

1. Generate a token:

   ```bash
   python3 -c "import secrets; print(secrets.token_urlsafe(48))"
   ```

2. Put it in `.env` as `DM_METRICS_TOKEN`, then run `docker compose up -d`. The worker's log says
   `metrics endpoint listening port=9464`.
3. Run Prometheus on the same Docker network as DossierMD. `docker network ls` lists it as the
   project's name followed by `_default`.
4. Save the token in a file that only Prometheus can read, and add a job to `prometheus.yml`:

   ```yaml
   scrape_configs:
     - job_name: dossiermd
       authorization:
         credentials_file: /etc/prometheus/dossiermd-token
       static_configs:
         - targets: ["worker:9464"] # "server:9464" on the quick start
   ```

The endpoint speaks plain HTTP, so the token is readable on the network it crosses. If Prometheus
runs on another machine, reach the port through a VPN or an SSH tunnel.

| Metric | What it counts |
| --- | --- |
| `dossiermd_http_requests_total` | Requests by `status` (`2xx` to `5xx`) |
| `dossiermd_http_request_duration_seconds_sum`, `_count` | Time to answer a request |
| `dossiermd_jobs_total`, `dossiermd_jobs_failed_total` | Background jobs started and failed, by `job` |
| `dossiermd_job_duration_seconds_sum`, `_count` | Time a job took, by `job` |
| `dossiermd_jobs_locked_total` | Jobs that found no usable key ticket, by `kind` |
| `dossiermd_queue_depth` | Jobs waiting in Redis |
| `dossiermd_db_pool_in_use`, `dossiermd_db_pool_capacity` | Each process's database connections |
| `dossiermd_db_connections`, `dossiermd_db_size_bytes` | The database's connections and size |
| `dossiermd_process_uptime_seconds`, `dossiermd_snapshot_timestamp_seconds` | When a process started, and when it saved its figures |

Every API process and the worker save their figures once a minute, and the endpoint serves the
newest ones of each, with a `process` label. So scrape once a minute, and add the processes up in
the query:

```text
sum(rate(dossiermd_http_requests_total{status="5xx"}[10m]))
```

A process that has saved nothing for three minutes is left out. When the scrape itself fails, the
worker is down.

The endpoint never serves names, addresses, ids or health data. It also leaves out the count per
route, because on a family's own server that shows which parts of the app a person uses. The
operator console still has it.

## The worker

The worker runs every scheduled job: reminders, erasure, retention, search indexing, connected
devices, scans and the nightly maintenance. Check it in two places:

1. Run `docker compose ps`. The `worker` row shows `(healthy)`. Once it has started, the worker
   writes a key to Redis every 20 seconds and the health check reads it, so the row turns
   `(unhealthy)` within about three minutes of the worker stopping or hanging. A busy worker stays
   healthy. While it starts, the row shows `(health: starting)` for up to 10 minutes.
2. On the **Observability** page, read **Worker snapshot**. It shows how long ago the worker last
   wrote its figures. More than three minutes is flagged as stale, which means the worker is down
   or stuck.

In the **Worker jobs** table, a job with failures needs a look at `docker compose logs worker`.
The counts start again when the worker restarts.

Two more places show work that has stopped:

- **Erasures** in the console lists erasure requests and side effects that have stopped retrying.
- `docker compose run --rm worker python -m app.cli restore-status` shows an unfinished restore
  replay. It exits with code 1 while one is pending.

## Backups

A nightly `pg_dump` from cron, as in [Back up and restore](back-up-and-restore.md), reports
nothing when it fails. Check its result instead:

1. Read when the last good dump finished. The nightly job writes the time to `last-good` only
   after the dump succeeded and `pg_restore` could read it back:

   ```bash
   cat /var/backups/dossiermd/last-good
   ls -lh /var/backups/dossiermd | tail -n 3
   ```

   You see today's or yesterday's date and time, and a dump of a similar size to the ones before.

2. To be told when a dump fails, add a check to cron that prints only on failure. Cron mails
   what a job prints, if mail is set up on the server:

   ```text
   30 4 * * * find /var/backups/dossiermd -name last-good -mmin -1560 | grep -q . || echo "No good DossierMD dump in the last 26 hours"
   ```

   For an alert that does not depend on mail, add `&& curl -fsS <your check URL>` to the end of
   the dump line instead. A dead-man check service alerts you when the calls stop.

3. Restore a dump into a test installation from time to time. Only a restore proves that the
   dump is usable.

If you use the whole-installation backups from [Configuration
settings](../../reference/configuration.md#whole-installation-backups), set
`DM_REGIONAL_BACKUP_HEARTBEAT_URL` to a dead-man check service. The worker calls it only after a
backup that finished and removed its expired sets cleanly, so the service alerts you when the calls
stop.

## A heartbeat from security operations

If you turn on security operations (`DM_SECOPS_ENABLED=true`), set `DM_SECOPS_HEARTBEAT_URL` to an
`https://` address from a dead-man check service. The worker posts to it at the end of each
detection run, every minute. When the posts stop, the worker or its security checks have stopped.
[The operator console](../../explanation/architecture/operator-console.md#security-operations)
describes the feature.

## Disk and database growth

Watch the free space on the disk that holds Docker's volumes:

```bash
df -h /var/lib/docker
docker system df -v
```

The second command lists each volume's size. The ones that grow:

| Volume | Grows with |
| --- | --- |
| `pgdata` | Every record, reading and setting. With the default `DM_BLOB_BACKEND=db`, also every uploaded file and photo. |
| `api-tmp`, `worker-tmp` | Uploads and archives being processed, and catalogue imports. They empty again afterwards. |
| `ollama_models` | Each chat or vision model you download. |
| `clamav_db` | The virus signatures, if scanning is on. |

The **Observability** page shows the database size over time and its largest tables. Device and
continuous-glucose readings are usually the largest. `DM_MEASUREMENT_COMPACTION=on` packs device
readings older than 30 days into compressed day chunks; see [Configure your
installation](configure.md#optional-features). The audit log is pruned nightly to its retention
windows, and the console's own history to 90 days.

Your dumps grow with the database. Keep the backup disk's free space in view too.
