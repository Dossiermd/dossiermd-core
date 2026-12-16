---
title: "ADR-0066: The phone apps connect to a server address the person types"
sidebar_label: "0066: Phone apps connect to your own server"
sidebar_position: 66
sidebar_custom_props:
  area: "Platform and architecture"
description: "The Android and iOS apps offer 'Your own server' beside the hosted regions, so a self-hoster can use the released apps, which drops the old fixed server list."
---

# ADR-0066: The phone apps connect to a server address the person types

- **Status:** Accepted
- **Date:** 2026-12-14
- **Deciders:** Project owner

## Context

A release build of the Android app talked only to a fixed list of the hosted service's servers,
and the iOS app had no server choice at all. A self-hoster had to build the app themselves, and
for iOS that meant re-signing it under their own Apple account. With the core published as
source-available code ([ADR-0063](/adr/0063-public-core-in-two-repositories)), the released apps
need to work with a self-hosted server.

The fixed list also stopped a scam where someone persuades a person to sign in to a look-alike
server. Any free-text server entry gives that up.

## Options considered

### Keep the fixed list

Self-hosters build their own app. This is safe against a look-alike server, but most
self-hosters cannot build and sign a phone app, so in practice they get only the web app.

### A separate self-hoster build

Ship a second app with a server field. Two store listings, two signing setups and a second set of
checks, for one field.

### A server address field in the released apps

"Your own server" sits beside the hosted regions on the sign-in screen. The app checks the address
before it switches.

## Decision

We will offer "Your own server" in the released Android and iOS apps. The rules:

- The address must be `https`, at the root of its origin; the app adds `/api/`. The app reads the
  server's public `client-policy` and switches only when it answers like a DossierMD server. The
  check sends no credentials and follows no redirect.
- The sign-in screen shows the chosen host plainly, with a warning to connect only to a server you
  run or trust. This replaces the fixed list as the defence against a look-alike server.
- The server's key is trusted on first use, as for any host without a built-in pin
  (`shared/tno-pins.json`), and a different key is refused afterwards.
- The server changes only while signed out, and the change clears the saved sign-in, the offline
  vault and the upload queue, so nothing crosses servers.
- Passkeys, app links and the hosted service's associated domains stay with the hosted service.
- The web app has no such field: it is served by the server it talks to.

## Consequences

Self-hosters use the released apps. A person can now be talked into signing in to a server that is
not ours; the visible host, the warning and the key check are what stand against that. Passkeys do
not work against a self-hosted server in the phone apps. If look-alike servers become a real
problem, we can add a confirmation step or a second warning without changing this decision.
