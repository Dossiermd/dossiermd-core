---
title: "Size your server"
sidebar_label: "Size your server"
sidebar_position: 0.5
description: "What each DossierMD container needs, the few measured memory figures the project has, and what makes disk and memory use grow."
---

# Size your server

This guide helps you choose a server for a Docker Compose installation. The project does not
publish a minimum server size, and the Compose file sets no memory or CPU limits. What follows is
what each part needs, the figures the project has measured, and what grows over time. Where there is
no figure, the guide says what drives the need so you can judge it.

## What runs

A production installation runs these containers. [Services, ports and
networks](../../reference/services-and-ports.md) describes each one.

| Container | Always on | What drives its memory and CPU |
| --- | --- | --- |
| `db` (PostgreSQL 16 with pgvector) | Yes | The size of your data and the number of open connections |
| `redis` | Yes | The background queue and rate-limit counters. Small. |
| `kms` | Yes | One process that holds the master key and takes part in every sign-in. Small. |
| `api` | Yes | Two uvicorn processes by default (`DM_API_WORKERS`). Decrypting long series for charts and building exports. |
| `worker` | Yes | Scheduled jobs, most of them at night, and background work such as search indexing and exports |
| `ai` | By default | The embedding model and the Whisper speech-to-text models |
| `ollama` | By default | The chat model you download, and the vision model if you add one |
| `clamav` | Only with malware scanning | The virus signatures, held in memory |
| `edge` (the proxy) | Yes, in production | Small |
| `parser-runner` | Yes, in production | Up to about 5 GB while it reads a large file, and nothing between jobs. `compose.selfhost.yml` caps it at 5 GB |

The restore runner is not part of the Compose stack, so its needs do not apply to a default
installation.

## Measured memory figures

The project has measured two containers. Both are peaks for a single request, not a test under
load.

| Container | Measured peak | Conditions |
| --- | --- | --- |
| `ai` | About 2.1 GB (2,079 MB) | The `large-v3-turbo` Whisper model and the embedding model loaded together |
| `clamav` | About 1 GiB (1,011 MiB) | Four files scanned at once, with the signature database of mid-2026. The database grows over time. |

There is no measured figure for the chat model. The default, `llama3.2:3b`, is about a 2 GB
download, and Ollama must hold the model in memory to answer. A larger model needs more.

If memory is short, turn the AI containers off. The assistant then quotes passages instead of
writing answers, and voice transcription stops. See [Turn on the AI
features](enable-ai-features.md#turn-the-ai-features-off).

## Database connections

Each API process opens up to 21 database connections (a pool of 10, 10 overflow, and one for
storing files), and the worker up to 11. With the default two API processes, that is 53, under
PostgreSQL's default limit of 100. Each extra API process adds 21. If you raise `DM_API_WORKERS` past four, raise
PostgreSQL's `max_connections` too.

## CPU

No figure exists. These use the most CPU:

- the assistant writing an answer with a local model on the CPU, which takes several seconds even
  with a small model
- speech-to-text for voice logging
- malware scans, if scanning is on
- the nightly jobs: search reindexing at 03:00, measurement compaction at 03:30 and the chart cache
  rebuild at 03:45, by the worker container's clock (UTC unless you set a time zone)
- opening long, dense series, such as a year of glucose readings, because each reading is
  decrypted

## Building the apps

With the published images, the server builds nothing. If you build the images yourself, the
`edge` image, which builds the web app and the console, takes several gigabytes of memory for a
few minutes: on a small server, use the published images, as [Install DossierMD on a
server](install-on-a-server.md#3-get-the-images) describes, or build on another computer and load
the images on the server.

## Disk

These use disk from the start:

- the images, including the `ai` image, which contains its models
- the chat model in the `ollama_models` volume, about 2 GB for the default
- the virus signatures in `clamav_db`, if scanning is on

These grow with use:

| What | Grows with |
| --- | --- |
| The database (`pgdata`) | Every record, reading and setting. With the default `DM_BLOB_BACKEND=db`, also every uploaded file and photo. |
| Device and glucose readings | The largest part for most people who connect a wearable or a CGM. `DM_MEASUREMENT_COMPACTION=on` packs device readings older than 30 days into compressed, encrypted day chunks. |
| `api-tmp` and `worker-tmp` | Files being processed. Uploads and archives spool here, and bulk food-catalogue imports download multi-gigabyte files here. They empty afterwards. |
| Your database dumps | Each nightly dump holds the whole database, including files stored in it. [Back up and restore](back-up-and-restore.md) keeps 35 days of them. |
| Container logs | Without limits, they grow without end. See [Monitor your installation](monitor-your-install.md#keep-the-logs-from-filling-the-disk). |

Some things are pruned on their own: the audit log to its retention windows (90, 365 and 730 days
by class), the operator console's metric history to 90 days, and finished export files when they
expire.

`DM_DEFAULT_STORAGE_MB` caps the stored files of each new family, if you want a ceiling. It is
unlimited by default. See [Configure your installation](configure.md#limits-per-family).

To keep files out of the database, store them on a separate disk or in S3-compatible storage with
`DM_BLOB_BACKEND`. See [Configure your installation](configure.md#where-file-contents-are-stored).

[Monitor your installation](monitor-your-install.md#disk-and-database-growth) shows how to watch
these numbers once the server runs.
