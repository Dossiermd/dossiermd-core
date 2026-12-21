---
title: "ADR-0068: A single-machine install parses documents in a locked-down sidecar"
sidebar_label: "0068: Single-machine parser sidecar"
sidebar_position: 68
sidebar_custom_props:
  area: "Operations and hardening"
description: "The production Compose file runs the parser broker as a network-less container on the same server, with a fresh child process per job, so uploads work on a one-machine install."
---

# ADR-0068: A single-machine install parses documents in a locked-down sidecar

- **Status:** Accepted
- **Date:** 2026-12-17
- **Deciders:** Project maintainers

## Context

[ADR-0047](/adr/0047-restricted-parser-runner) moved document parsing to a broker on a separate
host, which starts a fresh, user-namespace-remapped container for every job. The Compose file did
not start one, so on a one-machine install every upload, health-data import, GPS route and
voice log failed with "Document processing is unavailable". Nearly every self-hoster runs one
machine, so the feature most people expect first did not work for them.

The broker's per-job containers need a container engine of their own. On one machine that means
either the host's engine, whose socket is root on the host, or a privileged container running an
engine inside it.

## Options considered

### A privileged container running its own engine

Keeps one fresh container per job, unchanged. The cost is one privileged container on the
server: anything that escapes the broker is root on the host. It also needs cgroup v2, an engine
configured for user namespaces inside the container, and the job image loaded into that engine.

### A locked-down sidecar with one child process per job

The broker runs in an ordinary container with no outside network, no capabilities, a read-only
root, a non-root user, and memory and process caps. Each job is a new child process with the
same resource limits as the job container, an empty environment and its own scratch directory.
When a job ends, the broker kills every process in the container outside its own and the running
jobs' sessions. No privileged container, no engine, and it runs anywhere Docker does.

### Keep the parser on a separate host only

ADR-0047 unchanged; a one-machine install keeps failing every upload.

## Decision

The production Compose file (`compose.selfhost.yml`) runs the broker as a sidecar on the same
server, with the process runtime (`DM_PARSER_RUNTIME=process`). The broker image's `sidecar`
stage holds the job code and the broker. Only the API and the worker reach it, on an internal
network. The separate-host broker with one container per job stays the default runtime and
what a hosted deployment uses; ADR-0047 still holds for it.

On a self-hosted server the API and the worker may reach the runner over plain HTTP, still only
at a private address. The sidecar sits on an internal network that only the API and the worker
join, so TLS there would protect nothing a person outside the machine can reach, and running a
certificate authority for it is the kind of set-up a self-hoster should not need. The hosted
service keeps requiring HTTPS.

## Consequences

- Uploads, imports and voice logging work on a one-machine install with no extra setup.
- A parser exploit lands in a container with no outside network, no capabilities, no database
  credentials, no keys and no stored files; that much of ADR-0047 holds. Two things do not: it
  shares the kernel with the server, and jobs share one container. A job that took over its
  process can see later documents that pass through the same container until its own job ends
  and the broker kills it, and it can read the runner token, which lets it ask the broker for
  more parse jobs and nothing else.
- Two hosts remain the stronger set-up. An installation that wants it runs the broker on a
  second machine, as ADR-0047 describes, and points `DM_PARSER_RUNNER_URL` there.

## Where it lives

- [`parser_runner/process_runtime.py`](gh:parser_runner/process_runtime.py): the process runtime
- [`deploy/parser-runner/Dockerfile`](gh:deploy/parser-runner/Dockerfile): the `sidecar` stage
- [`compose.selfhost.yml`](gh:compose.selfhost.yml): the `parser-runner` service
- [`app/services/parser_client.py`](gh:app/services/parser_client.py): plain HTTP only off the hosted service
- [`tests/test_parser_process_runtime.py`](gh:tests/test_parser_process_runtime.py)
