---
title: "ADR-0073: The operator console has its own port, closed to the network by default"
sidebar_label: "0073: Console off the public ports"
sidebar_position: 73
sidebar_custom_props:
  area: "Operations and hardening"
description: "Both server Compose files serve the operator console on port 7402, published on the server's loopback address unless the operator names another, so the web app's public ports never serve it."
---

# ADR-0073: The operator console has its own port, closed to the network by default

- **Status:** Accepted
- **Date:** 2026-12-22
- **Deciders:** Project maintainers

## Context

The console controls the whole installation, and only its operators need it. The server Compose
files served it on the same ports as the web app, told apart by host name. Anyone who could reach
the web app could therefore reach the console's sign-in page and its API, by sending the console's
name. Leaving that name out of public DNS did not change this.

## Options considered

### A proxy rule that admits private addresses only

One line in the Caddyfile. It depends on the client address that Caddy sees, and Docker can replace
that address: when its userland proxy carries a connection, a stranger on the internet appears as
the bridge gateway, a private address. The rule would then admit the people it is there to refuse,
without any sign that it does.

### A profile that leaves the console out until it is asked for

Safe while off, but it has to be turned on to be used, and it is then on the public ports again.

### A port of its own, published on the loopback address

Docker decides who can connect before Caddy sees anything, so a replaced client address does not
matter. The console's address gains a port number.

## Decision

We will serve the console on port 7402 in `compose.selfhost.yml` and `compose.quickstart.yml`, and
publish that port on `DM_ADMIN_BIND`, which is `127.0.0.1` unless the operator sets it. An operator
opens the console through an SSH tunnel, or sets `DM_ADMIN_BIND` to a home network or VPN address.
Opening it to the internet takes a deliberate `0.0.0.0`.

The console's origin is `https://<DM_ADMIN_HOST>:7402` in every case. Changing who can reach it
changes no origin, no token issuer and no passkey.

## Consequences

- A new install has no console on the internet, and nobody has to do anything for that.
- The first sign-in takes one more step: a tunnel and a hosts-file line, or `DM_ADMIN_BIND`.
- A certificate from Let's Encrypt still needs the console's name in public DNS, because the check
  arrives on port 80. That port answers the check and a redirect, and nothing else, for that name.
- An install made before this change finds its console at the new address after the upgrade.
  Operator passkeys are bound to the host name, so they keep working.
- A person who puts their own proxy in front must keep the console on a separate, private listener
  to keep this property.
