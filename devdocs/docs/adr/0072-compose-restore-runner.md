---
title: "ADR-0072: A Compose install checks a backup in a locked-down runner on the same server"
sidebar_label: "0072: Compose restore runner"
sidebar_position: 72
sidebar_custom_props:
  area: "Operations and hardening"
description: "The Compose files run the restore runner as a network-less container that serves one restore over a socket, so an encrypted family backup can be restored without a container engine of its own."
---

# ADR-0072: A Compose install checks a backup in a locked-down runner on the same server

- **Status:** Accepted (what the runner checks superseded by [ADR-0092](/adr/0092-backup-rows-and-files-in-members))
- **Date:** 2026-12-21
- **Deciders:** Project maintainers

## Context

`python -m app.cli restore` treats a backup file as untrusted input. Before it derives a key or
writes anything, a separate restore runner reads the file within fixed budgets and checks that
its records form a consistent graph. Until now the command started that runner itself, as a
fresh user-namespace-remapped container on an engine of its own. Neither Compose file provides
such an engine, so on the documented stack every restore of an encrypted family backup stopped
with `error: backup restore failed.` A self-hoster's family backups could not be restored.

[ADR-0068](/adr/0068-single-machine-parser-sidecar) met the same problem for the document
parser: the one-container-per-job design needs an engine, and on one machine that means either
the host's engine, whose socket is root on the host, or a privileged container running one.

## Options considered

### A privileged container running its own engine

Keeps the per-restore container unchanged. Anything that escapes it is root on the host, and it
needs cgroup v2 and an engine set up for user namespaces inside the container.

### A locked-down runner container that serves one restore

The `restore-runner` service runs the same image with no network at all, no capabilities, a
read-only root, a non-root user, one CPU, and memory and process caps with no swap. Its first
process listens on a Unix socket in a small in-memory volume that only it and the operator's
one-shot `restore` job mount, accepts exactly one connection, and starts the fixed inventory
worker with that connection as its standard input and output and an empty environment. The
frames on the socket are the same as before. The first process ends when the worker exits, when
the operator closes its end, or when the restore's time budget runs out, and its exit ends every
other process in the container. So a worker that a hostile file took over cannot outlive its
job, and every restore starts a fresh container.

### Keep restore off the Compose stack

Unchanged code; a self-hoster keeps backups they cannot restore and must move families with
portable archives instead.

## Decision

Both Compose files carry an optional `restore` profile with the `restore-runner` service and a
`restore` job. The job sets `DM_RESTORE_RUNNER_SOCKET`, and the command then checks the backup
through that socket instead of starting a container. With the setting empty, the command starts
its own container as before.

## Consequences

- An encrypted family backup made on a Compose install restores on a Compose install with one
  command and no extra set-up.
- The runner still has no network, no keys, no database credentials and no recovery phrase. A
  file that takes over the worker lands in a container that can reach nothing but the operator
  side of its own socket, which keeps checking every frame it receives.
- Unlike the per-restore container, the runner shares the kernel with the server without its own
  user namespace, and it runs as the same user id as the operator job, which is how the job can
  reach a socket with mode `0600`. The two share only the socket's volume.
- A runner left waiting, before any restore connected, serves the next restore that connects.
  Only containers that mount the `restore-socket` volume can connect, and the profile is never
  started with the rest of the stack.

## Where it lives

- [`restore_runner/sidecar.py`](gh:restore_runner/sidecar.py): serves one connection, then becomes the worker
- [`app/backup/runner.py`](gh:app/backup/runner.py): `SocketRestoreRunner`, the operator side
- [`compose.selfhost.yml`](gh:compose.selfhost.yml) and [`docker-compose.yml`](gh:docker-compose.yml): the `restore-runner` and `restore` services
- [`tests/test_restore_socket_runner.py`](gh:tests/test_restore_socket_runner.py)
