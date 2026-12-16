---
title: "ADR-0065: The public code is source-available under the PolyForm Shield License"
sidebar_label: "0065: Source-available under PolyForm Shield"
sidebar_position: 65
sidebar_custom_props:
  area: "Platform and architecture"
description: "The public repository is licensed under PolyForm Shield 1.0.0 rather than AGPL-3.0: anyone may read, run and change it except to compete, and contributions come under a CLA."
---

# ADR-0065: The public code is source-available under the PolyForm Shield License

- **Status:** Accepted
- **Date:** 2026-12-13
- **Deciders:** Project owner

## Context

[ADR-0063](/adr/0063-public-core-in-two-repositories) planned to release the public code under
AGPL-3.0, once legal review confirmed it. Before the first push, the project chose a licence
that lets anyone read, run and change the code, but does not let another party offer it as a
competing service. The project also needs to be able to change the terms of future releases,
so contributions must come with the rights to do that.

## Options considered

### AGPL-3.0

An OSI open-source licence. A competitor may run the code as a service as long as it publishes
its changes. That does not protect the hosted service.

### A licence that converts to open source after a delay

The Functional Source License and similar licences become Apache-2.0 or MIT after two to four
years. The project does not want its code to convert.

### PolyForm Shield 1.0.0

A short, plain-language source-available licence. Any use is permitted except providing a
product that competes with the software, or with a product the licensor provides using it. It
has a patent licence, a patent-defence clause and a 32-day cure period, and it does not convert.

## Decision

We will license the public repository under the PolyForm Shield License 1.0.0, with no
conversion date. The licensor is named "DossierMD" in the `Required Notice` line of
[`LICENSE`](gh:LICENSE). There is no `Licensor Line of Business` line.

Outside contributions need a signed Contributor License Agreement ([`CLA.md`](gh:CLA.md)). It grants
the licensor, and its successors and assigns, a licence to use each contribution under any terms.
A check on every pull request requires it. The project still takes contributions only as
ADR-0063 describes.

This replaces the licence point of ADR-0063. The rest of ADR-0063 stands.

## Consequences

- DossierMD is source-available, not open source in the OSI sense. The documentation says
  "source-available".
- Any use is allowed except providing a product that competes with DossierMD, or with a product
  the licensor offers using it (the licence's Noncompete clause). Self-hosting for yourself, your
  family or your own organisation is allowed; offering DossierMD to others as a competing service
  is not.
- Distributions that accept only OSI licences, such as Debian or F-Droid, cannot package it.
- Bundled third-party code keeps its own licence. A dependency under a strong copyleft licence
  cannot be added to code that is shipped.
- The licensor has no company yet. When one is formed, it takes over the licence and the CLA
  grants as successor. That formalisation is a legal step outside the repository.
