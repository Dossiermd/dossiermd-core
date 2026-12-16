---
title: "ADR-0062: Clients state their version and capabilities, and the server can require a minimum version"
sidebar_label: "0062: Client version signal and floor"
sidebar_position: 62
sidebar_custom_props:
  area: "Platform and architecture"
description: "Every request from the web, Android and iOS apps carries the client kind, version and a capability list; an operator can set a minimum version per client, refused with one generic 426 answer that never ends a session."
---

# ADR-0062: Clients state their version and capabilities, and the server can require a minimum version

- **Status:** Accepted
- **Date:** 2026-12-05
- **Deciders:** Project owner and maintainers

## Context

Three clients share one API. Phone apps stay installed for months, and a browser tab can hold
an old build for days. Until now the server could not tell which build it was talking to, and
it had no way to tell an old build to stop. A change to a wire format, a key-custody mode or a
sign-in parameter therefore had to keep every old build working for ever, or break it without
a message. The clients also had no rule for a mode they did not know: the web app read an
unknown custody mode as the older, weaker one.

Before the first public release these rules cost little. After it, each one needs a migration
of installed apps.

## Options considered

### One `User-Agent` string

Browsers do not let a page set it, and it mixes the app version with the device model and
operating system, which we do not want to receive.

### A version number in the URL (`/v2/...`)

Versions the API, not the client. It does not say what a given build can do, and it cannot
ask one build to update.

### Three small request headers and one refusal code

The client states its kind, its version and a short list of capability names. The server
reads them leniently and can refuse a stated version below an operator-set minimum.

## Decision

Three request headers, sent by the web, Android and iOS apps on every request:

| Header | Value | Example |
| --- | --- | --- |
| `X-Client` | `web`, `android` or `ios` | `android` |
| `X-Client-Version` | The app version: one to four numeric parts, with an optional leading `v` | `v1.4.2` |
| `X-Client-Capabilities` | Comma-separated lowercase names | `upgrade_required,vault_key_epoch` |

- The values come from the build. They are the same for every user of that build, and they
  carry no user, account, device, locale or operating-system data.
- The server parses them leniently. A missing or unreadable header means "unknown" and is
  never refused for that reason. API keys, the Home Assistant plugin, assistant connectors and
  scripts send none and keep working.
- The server does not log the values and does not use them as metric labels.
- Handlers read the parsed signal (`get_client_signal`) to choose a response an older build
  can decode. A capability name is added when a client learns to handle something the server
  could not otherwise send it.

The minimum version:

- The operator sets `DM_MIN_CLIENT_VERSION_WEB`, `DM_MIN_CLIENT_VERSION_ANDROID` and
  `DM_MIN_CLIENT_VERSION_IOS`. Blank means no minimum. A value that is not a version stops
  the server at startup.
- A request that states a known kind and a readable version below the minimum gets HTTP 426
  with `detail.code` `client_upgrade_required`, on every route except the policy endpoint and
  the health probes.
- `GET /client-policy` is public and returns the three minimums and nothing else. It says
  what a client must be, never what the server is. Clients read it at start.
- A client that receives the refusal, or finds itself below the minimum at start, shows a
  blocking "Update required" screen: a reload prompt on the web, a store link on phones. The
  state lives in memory only. It never ends the session, removes stored data or drops entries
  waiting to be sent. A client accepts the refusal only as the server's own JSON answer with
  that code.
- The minimum is a compatibility tool, not a security control. A client that hides its
  version is not refused.

Unknown modes: a client that receives a custody mode, key suite or similar value it does not
know treats it as "update required". It never falls back to an older behaviour.

The supported window for phone apps is 90 days: any version released in the last 90 days
keeps working. The operator applies it by never setting a phone minimum above the oldest
version released within that window.

The API contract is checked in CI: a pull request that removes an operation or field, narrows
a type or adds a required request field fails unless the change is listed, with a reason, in
`openapi-compat-allowlist.json`.

## Consequences

- A format change can be rolled out in steps: ship clients that state a capability, serve the
  new format to them, then raise the minimum once the 90-day window has passed.
- HTTP 426 normally announces a protocol switch and carries an `Upgrade` header. We use the
  status for its name only and send no `Upgrade` header, because proxies treat that header as
  a connection instruction.
- A server, or a fault in one, can show the "Update required" screen to any client that
  accepts it. It cannot remove data or sign anyone out. On phones the screen offers "View
  offline copy" to a signed-in person: the app then reads the copy saved on the device, behind
  the app lock as usual, and sends nothing to the server except the public policy check until
  it is updated. So the screen cannot be used to keep a person from their own saved records.
- The store link on phones is built into the app. The server cannot supply or change it.
- The operator console and the marketing site do not send the headers.
