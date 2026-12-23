---
title: "ADR-0071: A three-container quick start beside the full setup"
sidebar_label: "0071: Three-container quick start"
sidebar_position: 71
sidebar_custom_props:
  area: "Operations and hardening"
description: "compose.quickstart.yml runs the key service, the API, the worker and the edge in one image, each as its own user, beside Postgres and Redis. compose.selfhost.yml stays the full setup."
---

# ADR-0071: A three-container quick start beside the full setup

- **Status:** Accepted (the optional parser runner superseded by [ADR-0085](/adr/0085-quick-start-runs-the-parser))
- **Date:** 2026-12-21
- **Deciders:** Project maintainers

## Context

The production Compose file, `compose.selfhost.yml`, runs one container per part: the edge, the
API, the worker, the key service, the parser runner, Postgres and Redis, plus a one-shot
migration. That is seven long-running containers before AI or malware scanning, and each one
has its own image to pull, scan and upgrade.

Most people who try a self-hosted health record start from one small server and want it running
in minutes. Comparable projects run an app container and a database. The full setup suits a home
lab that already runs many services, but it is a lot to take in on the first day, and it works
against the design principle of progressive disclosure: the simple path should be simple, with
the full setup one step away.

Two parts are separate for security, not convenience. The key service holds the master key, so
code running in the API cannot read it ([ADR-0032](/adr/0032-kms-sidecar)). The parser runner
reads untrusted files with no network at all ([ADR-0068](/adr/0068-single-machine-parser-sidecar)).

## Options considered

### Keep one container per part, with a shorter install

Keeps every boundary as it is. The install already writes `.env` in one command, so a shorter
install changes little: the person still runs, upgrades and reads the logs of seven containers.

### One image for everything, Postgres and Redis included

The fewest containers. We would then ship Postgres and Redis security updates in our own
releases, and a database upgrade would mean a new DossierMD image.

### One app image beside the official Postgres and Redis images

The edge, the API, the worker and the key service run in one image as separate processes, each
as its own Unix user, started by a small supervisor. Postgres and Redis keep their upstream
images, which patch on their own schedule. The parser runner stays its own container, because a
process inside the app container cannot be cut off from the network the way a container can.

## Decision

We will ship `compose.quickstart.yml` with three containers: `server` (the root `Dockerfile`,
target `server`), `db` and `redis`. Reading uploaded documents is the optional `documents`
profile, which adds the parser runner exactly as the full setup runs it. `compose.selfhost.yml`
stays the full setup, and both read the same `.env`, so a person can move from one to the other.

The supervisor (`deploy/server/supervisor.py`) starts as root only to switch users: the
container drops every capability except `SETUID`, `SETGID` and `KILL` (to stop the parts), and sets
`no-new-privileges`. It
gives the key service the master key and its tokens and nothing else; it starts the migrations,
the API and the worker with the master key and the key service's own settings blanked, each with
the key-service token the full setup gives that part; and it starts Caddy with the two site
addresses only. Caddy starts first: the container lets every user bind ports from 80 up, so
Caddy holds 80 and 443 before any other part runs, and the supervisor turns off Caddy's admin
API (`DM_EDGE_ADMIN=off`), which would otherwise let anything on the shared loopback replace its
config. The full setup keeps it, inside the edge container only, for its health check. The API and
the worker share the `appuser` user, because each reads files the other writes 0600, so each runs
from a copy of the interpreter that `appuser` may execute but not read: the kernel then marks the
process non-dumpable, and neither can read the other's environment (the worker's key-service
token) or memory. The key
service and the API listen on the loopback address. The image takes
Caddy, the built apps and the Caddyfile from the edge target, and the key service's files from
the same lock and source as the `kms` image, so the quick start runs what the full setup runs.

## Consequences

- A first install is three containers and about 1.2 GB of memory with no documents, AI or
  scanning. It signs up and signs in through the same end-to-end check as the full setup.
- The boundary around the master key is now a user boundary inside one container in the quick
  start, not a container boundary. Code running as the API's user cannot read the key service's
  environment or memory, but it shares a kernel namespace and a file system with it. A person who
  wants the container boundary uses the full setup.
- AI, malware scanning and the 72-hour recovery service need the full setup.
- The root `Dockerfile` now builds three images (`api`, `edge`, `server`), and the edge's build
  moved there from `deploy/edge/Dockerfile`, so the server image reuses it rather than copying
  it. Each release publishes one more image, `dossiermd-server`.
- If the supervisor proves fragile, or if a part needs its own resource limits, we revisit this
  in favour of the full setup only.
