---
title: "ADR-0055: MCP servers for AI assistants, in two separate realms, off by default"
sidebar_label: "0055: MCP servers behind flags"
sidebar_position: 55
sidebar_custom_props:
  area: "Accounts and access"
description: Why AI assistants reach DossierMD through MCP servers in two separate realms, both off by default.
---

# ADR-0055: MCP servers for AI assistants, in two separate realms, off by default

- **Status:** Accepted
- **Date:** 2026-11-14
- **Deciders:** Project maintainers

## Context

People already use general-purpose AI assistants (Claude, ChatGPT and others) and want to ask
them about their own records: "how has my blood pressure moved since the dose change?", "help
me prepare for Tuesday's appointment". The Model Context Protocol (MCP) is the open standard
those assistants use to call outside tools. DossierMD already had a public API with personal
access tokens ([ADR-0029](/adr/0029-public-api-with-personal-access-tokens)), but an assistant
can't use a REST API without a custom integration for each one.

Connecting an assistant raises three problems:

- Where the data goes. Everything the assistant reads goes to its provider. DossierMD can't
  take it back.
- Text people wrote is untrusted input to the model. A note that says "ignore your
  instructions" must not steer the assistant.
- Writes. An assistant that adds entries could add the wrong one, or add it twice.

## Options considered

### Document the public API and let people wire it up

No new surface. Hosted assistants can't use it without OAuth and discovery, and every rule about
what an assistant may see would be left to the integration.

### One MCP server for every audience

Less code. It would put different credentials and data sets behind one endpoint and one code
path.

### Separate realms on one protocol core, each off until someone turns it on

A patient connector over the public API's rules, with room for other realms that an extension
mounts. Realms share only the protocol core, never credentials.

## Decision

We ship the patient connector as one realm on a shared protocol core, and it does nothing until
it is turned on. DossierMD runs no model; the assistant the user chose does the reasoning.

**The patient connector** (`/api/v1/mcp`):

- It is behind the operator feature flag `mcp_connector`, off by default and targetable per
  family ([ADR-0015](/adr/0015-operator-feature-flags),
  [ADR-0034](/adr/0034-new-features-ship-switched-off)). While a family doesn't have it, the
  endpoint, the OAuth endpoints and discovery all answer `404`, and the AI assistants page is
  hidden on every client.
- Hosted assistants connect through OAuth 2.1 with PKCE. The consent page leads with the host
  the data will go to, because that is the one fact DossierMD can vouch for. Local tools such as
  Claude Code use a token (`dmc_…`) the patient creates. Either way the patient re-confirms who
  they are first, and a connection reaches one family.
- Access is read-only unless the patient chooses **Read and add entries**. Three tools can add
  one entry each (a reading, a dose, a calendar event). Each write is a preview, shown to the
  patient, then a confirmation that must match it exactly, with an idempotency key so a retry
  never writes twice. Nothing can be changed or deleted.
- Anything marked private (`exclude_from_processing`) never leaves, not even as a count or a
  search hit ([ADR-0006](/adr/0006-data-tiers-and-processing-opt-out)). People's own text is
  wrapped in fixed markers and the assistant is told it is data, not instructions.
- Readings an assistant adds are labelled **Assistant** with the approved client name. Only the
  connector can stamp that label.
- Tokens are stored as SHA-256 digests ([ADR-0009](/adr/0009-capability-tokens-stored-hashed)).
  Each tool call writes one audit row naming the tool and its outcome, never its arguments.

**Realm separation:**

- The shared protocol core imports no realm, and a test fails the build if one realm imports
  another. Each realm's credential is refused everywhere else.

## Consequences

- A server that never turns the flag on has no new way in.
- Patients get a supported way to use their assistant of choice, with the disclosure stated up
  front. The provider's terms then apply to what it read.
- The wrapping markers reduce prompt-injection risk; they can't make every model obey. That
  residual trust sits with the provider the patient chose.
- Some areas (cycle tracking, the journal, genetics, document contents and others) are not
  exposed in this version; each needs its own decision.
- A developer API token (`dmk_…`) is refused on the MCP endpoint and an MCP token is refused on
  the API, so one credential can't become the other.

## Where it lives

- [`app/mcp/`](gh:app/mcp/): the shared protocol core
- [`app/mcp_patient/`](gh:app/mcp_patient/): patient reads, search, prompts and writes
- [`app/services/mcp_connector/`](gh:app/services/mcp_connector/): OAuth, clients and tokens; [`app/api/me_mcp.py`](gh:app/api/me_mcp.py): the patient's connections
- [`tests/test_mcp_realm_guard.py`](gh:tests/test_mcp_realm_guard.py), [`tests/test_mcp_patient_writes.py`](gh:tests/test_mcp_patient_writes.py), [`tests/test_mcp_oauth.py`](gh:tests/test_mcp_oauth.py)
