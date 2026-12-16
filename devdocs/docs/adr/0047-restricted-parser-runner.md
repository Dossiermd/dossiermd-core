---
title: "ADR-0047: Documents are parsed in a restricted runner on a separate host"
sidebar_label: "0047: Restricted parser runner"
sidebar_position: 47
sidebar_custom_props:
  area: "Operations and hardening"
description: Why untrusted documents are parsed in a restricted runner rather than inside the API or worker.
---

# ADR-0047: Documents are parsed in a restricted runner on a separate host

- **Status:** Accepted
- **Date:** 2026-10-20
- **Deciders:** Project maintainers

## Context

DossierMD reads text out of the files people upload: PDFs, scanned images (through OCR),
password-protected ZIPs, DICOM studies and exports from health apps. The libraries that do
this (pdfminer.six, pikepdf, pyzipper, RapidOCR, Tesseract and others) are large C and Python code
bases that consume attacker-supplied bytes. A parser bug is one of the most likely ways for a
hostile file to run code.

From July 2026 extraction ran in a child process on the API or worker host, with resource
limits (address space, CPU, file size, no core dumps), its own process group, and an
environment stripped of every `DM_*` secret. That stopped a decompression bomb from taking the
host down and kept secrets out of the child's environment. It did not change where the child
ran: on the same machine and kernel as the process holding the database connection and the
KMS client, with the same filesystem. Escaping a process boundary is a smaller step than
escaping a separate host.

## Options considered

### Keep the local subprocess

Cheap and already built. The blast radius of a parser exploit stays the API host.

### A stricter local sandbox

Add seccomp profiles or a user namespace to the local child. Better, but the child still shares
a kernel with the application's secrets, and each layer is host-specific to configure and test.

### A separate parser host, one fresh container per job

Move parsing to a broker on a dedicated Linux host that holds no application secrets, database
access or patient files. Each job runs in a new, locked-down container. The API sends the bytes
and receives text over an authenticated private connection.

## Decision

We parse documents only through a private, authenticated parser broker on a separate host.
There is no same-host subprocess and no in-process fallback for document extraction.

- The broker ([`parser_runner/`](gh:parser_runner/)) is its own application. It is never
  mounted in the patient API, and the API and worker never start a parse container
  themselves; only the broker host runs parse jobs.
- Every job is a fresh container from an image pinned by digest, with a remapped non-root user,
  no network, no capabilities, no-new-privileges, a read-only root filesystem, one 256 MiB
  writable tmpfs, 2 GiB of memory, 32 processes, one CPU, 60 seconds of CPU and at most
  120 seconds of wall time.
- The broker authenticates before reading a request body. It admits one job per family and two
  per runner, and bounds pending work.
- The wire format is versioned binary framing. Lengths are checked before reads, metadata is
  capped (64 KiB, depth eight, closed keys), and extracted text is capped at 4 MiB. Refusals are
  fixed codes; parser output on standard error is discarded.
- The API connects with `DM_PARSER_RUNNER_URL` and `DM_PARSER_RUNNER_TOKEN` through
  [`parser_client.py`](gh:app/services/parser_client.py), pinning the validated private address
  while keeping TLS hostname verification.

## Consequences

- A parser exploit lands in a throwaway container on a host that holds no database
  credentials or encryption keys and stores no files; a compromise exposes only the documents
  passing through it while it lasts.
- Parsing needs a second machine: a Linux host with cgroup v2 and a dedicated container engine
  (see [sidecars](../explanation/architecture/sidecars.md#the-parser-runner)). The default Docker Compose stack does
  not start one. Without a runner, document uploads, extraction and the other runner
  operations fail closed with a retryable error. Originals already stored stay downloadable under
  the usual permissions and scan gate ([ADR-0042](/adr/0042-scan-after-store-egress-gate)).
  `DM_PARSER_SANDBOX=false` turns every runner operation off; it is not a way to parse locally.
- This is a real cost for small self-hosted installs. We accepted it so that no deployment
  parses hostile documents next to its keys.
- The same broker route carries other operations that read hostile bytes: upload preparation,
  route and health imports, image sanitising and DICOM previews. Splitting a forwarded email
  into its parts, and parsing its calendar invites, still run in a local, limited child process
  with no secrets in its environment (in-process when `DM_PARSER_SANDBOX=false`).
- A hosted production deployment refuses to start unless the parser sandbox is on, the runner
  URL is HTTPS and the token is at least 32 bytes.

Related: [ADR-0037](/adr/0037-email-in) (forwarded email is hostile input),
[ADR-0018](/adr/0018-ai-runs-inside-the-deployment).

## Where it lives

- [`parser_runner/`](gh:parser_runner/): the broker (`main.py`), container runtime (`runtime.py`), scheduler and wire contract (`contract.py`)
- [`app/services/parser_client.py`](gh:app/services/parser_client.py), [`app/services/sandbox.py`](gh:app/services/sandbox.py): the API side
- [`tests/test_parser_runner.py`](gh:tests/test_parser_runner.py)
