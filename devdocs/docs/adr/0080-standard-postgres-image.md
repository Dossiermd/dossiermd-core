---
title: "ADR-0080: Run the standard PostgreSQL image"
sidebar_label: "0080: Standard PostgreSQL image"
sidebar_position: 80
sidebar_custom_props:
  area: "Platform and architecture"
description: "The database runs on the standard PostgreSQL 16 image. The pgvector extension and package are gone, because nothing used them."
---

# ADR-0080: Run the standard PostgreSQL image

- **Status:** Accepted
- **Date:** 2026-12-22
- **Deciders:** Project maintainers

## Context

[ADR-0002](/adr/0002-postgres-redis-and-a-worker) chose the pgvector build of PostgreSQL, because
the assistant's embeddings were stored in a `vector` column.
[ADR-0025](/adr/0025-envelope-v2-and-encrypted-vectors) then encrypted them, and they have been
ranked in memory since. No column, index or query has used the extension from that point on, but
every installation still needed an image or a server that offers it.

## Options considered

### Keep it in case a vector index is needed later

An index over plaintext vectors would leak the text they were made from, which is why ADR-0025
removed it. Keeping the extension helps only a design we have already refused.

### Use the standard image

Any PostgreSQL 16 server with the bundled `pg_trgm` extension is enough.

## Decision

We will run the standard `postgres:16-bookworm` image, pinned by digest, and remove the `vector`
extension and the `pgvector` Python package. This replaces the image choice in ADR-0002; the rest
of that record stands.

## Consequences

- A self-hoster can point the application at any PostgreSQL 16 server.
- The migration drops the extension. It does not need the pgvector files, so an existing database
  can move to the standard image first.
- An extension that an administrator installed belongs to that role, so the migration leaves it in
  place, unused. The administrator can drop it.
- A dump made before this change still creates the extension. On the standard image that one
  statement fails and the rest loads. A regional restore stops at it, so restore such a set on a
  server that has pgvector, then migrate.
- **Revisit if** encrypted vectors can be ranked inside the database.

## Where it lives

- [docker-compose.yml](gh:docker-compose.yml): the pinned image
- [app/rag/retrieval.py](gh:app/rag/retrieval.py): ranking in memory
