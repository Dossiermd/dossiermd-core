---
title: "ADR-0085: The quick start always runs the parser runner"
sidebar_label: "0085: Quick start runs the parser"
sidebar_position: 85
sidebar_custom_props:
  area: "Operations and hardening"
description: "The quick start's parser container is no longer optional, because every upload needs it."
---

# ADR-0085: The quick start always runs the parser runner

- **Status:** Accepted. Changes one part of [ADR-0071](/adr/0071-three-container-quick-start)
- **Date:** 2026-12-23
- **Deciders:** Project maintainers

## Context

The quick start left the parser runner out unless the person turned on a `documents` profile. The
idea was that only reading a file's text needs it. That is not so: the runner also checks every
file before it is stored, so on a new quick start each upload was refused with "Document
processing is unavailable", the setup's own document step included.

## Options considered

### Keep it optional and hide uploads until it is on

Keeps three containers. Documents are a main part of a health record, and a new person would not
find them.

### Store files unchecked without it

Keeps three containers and uploads. It needs a second path around the check that
[ADR-0047](/adr/0047-restricted-parser-runner) made the only one.

### Always run it

One more container, the same one the full setup runs. It uses about 50 MB while it waits.

## Decision

`compose.quickstart.yml` always starts `parser-runner`, and `DM_PARSER_SANDBOX` is on there as in
the full setup. There is no `documents` profile.

## Consequences

- The quick start is four containers and about 1.3 GB of memory. A server that reads large files
  needs more: the runner may use up to 5 GB.
- Uploads, health-data file imports, meal photos and voice logging work from the first start.
- The self-host check in CI takes a new person through the whole setup on both files, uploads
  included.
