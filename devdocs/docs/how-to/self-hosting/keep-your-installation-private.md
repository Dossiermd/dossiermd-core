---
title: "Keep your installation private"
sidebar_label: "Keep it private"
sidebar_position: 0.4
description: "Decide who can reach your DossierMD before you install it, and set it up so that only your computer, your home network or a private tunnel can."
---

# Keep your installation private

This guide helps you decide who can reach your DossierMD, and shows how to keep it off the
internet. Read it before you install, because the choice changes three things in the install.

We recommend a private installation. DossierMD holds health records. Its sign-in and sign-up
pages are open to anyone who can reach its address, so on the internet every stranger and every
scanner can try them. On a private installation, only people already on your network can.

A private installation still needs the rest of the care: real secrets, backups and updates.

## Decide who can reach it

| Choice | Who can reach it | Use it when |
| --- | --- | --- |
| This computer only | The computer that runs it | You are trying DossierMD, or one person uses it on that computer |
| Your home network or a private tunnel | Devices on your home network, or devices you added to the tunnel | A family uses it. **This is the choice we recommend.** |
| The internet | Anyone | Someone must reach it from a device you cannot add to a tunnel |

A **private tunnel** is software that joins your own devices into one network over an encrypted
connection, for example a VPN built on WireGuard. Only devices you add can reach the server, from
home or away. The server opens no port to the internet.

## What the Compose files publish

Know this before you run anything. [`docker-compose.yml`](gh:docker-compose.yml) is written for
development. A plain `docker compose up` publishes three ports, on `127.0.0.1` only, the address
a computer uses to talk to itself:

| Port | What answers |
| --- | --- |
| 7400 | The API |
| 7401 | The web app, built and served by the `edge` proxy |
| 7402 | The operator console, built and served by the `edge` proxy |

Other devices, on your home network or on the internet, cannot reach them.
[`compose.selfhost.yml`](gh:compose.selfhost.yml), the server file the install guide uses,
publishes only its proxy: ports 80 and 443, for the web app, on every network interface unless you
set `DM_EDGE_BIND`, and port 7402, for the operator console, on `127.0.0.1` unless you set
`DM_ADMIN_BIND`. [`compose.quickstart.yml`](gh:compose.quickstart.yml) does the same.

:::danger[A host firewall may not protect a published port]
On Linux, Docker publishes a port with its own firewall rules, and they apply before the rules
of tools such as `ufw`. A port that the firewall tool reports as closed can still be open. Do not
rely on the host firewall to hide a port. Change what Docker publishes instead.
:::

## Reach it from this computer only

This is what the tutorial stack from [Run DossierMD on your computer](../../tutorials/run-locally.md)
does without any change. To check it, start the stack, then list the published ports:

```bash
docker compose ps
```

Each entry with `->` in the `PORTS` column starts with `127.0.0.1:`. One that starts with
`0.0.0.0:` or `[::]:` is published on every interface: look for a `docker-compose.override.yml`
that changes the ports.

:::warning[On Linux, use Docker Engine 28.3.3 or later]
Earlier versions had faults that let other computers on the same local network reach a port
published on `127.0.0.1`. Docker Engine 28.0.0 fixed the main one, and 28.3.3 fixed another that
appeared after a firewall reload. Check your version with `docker version`.
:::

This stack runs in development mode with development servers. It is a place to try DossierMD. For
a family's real records, use the next section.

## Reach it from your home network or a private tunnel

Follow [Install DossierMD on a server](install-on-a-server.md), with the three differences below.
The server can be a small computer at home, or a rented server that you reach only through the
tunnel.

Do these two things first:

- Do not forward ports 80 or 443 on your router to the server.
- On a rented server, close every inbound port except the one your tunnel software needs, in the
  provider's firewall.

### 1. Point the names at the private address

DossierMD needs HTTPS and a DNS name for the web app and one for the console, even in private.
The browser stores the sign-in cookies only from an HTTPS page, and passkeys need a domain name
([Serve DossierMD over HTTPS](serve-over-https.md#why-https-is-required)).

Make `app.example.com` and `admin.example.com` resolve to the server's private address. That is
its address on your home network, such as `192.168.1.20`, or its address inside the tunnel. You
can set the names in your home router's DNS, in the tunnel software's DNS, or as records in a
public DNS zone that hold the private address. A record that holds a private address tells an
outsider the name exists, and nothing more. Some home routers refuse to pass on a public record
that holds a private address. If the name does not resolve at home, set it in the router instead.

### 2. Publish the proxy on the private address only

In `compose.selfhost.yml`, the `edge` service publishes ports 80 and 443 on every interface
unless `DM_EDGE_BIND` names one address. Before [step 4 of the install
guide](install-on-a-server.md#4-start-dossiermd), add it to `.env`:

```ini
DM_EDGE_BIND=192.168.1.20
```

Use the server's own private address in place of `192.168.1.20`. Docker then accepts
connections to the proxy only on that address. Give the server a fixed address, for example with
an address reservation in the router. If the address changes, the `edge` container fails to
start.

The operator console stays on the server's own `127.0.0.1`, and you reach it through an SSH tunnel.
To open it to your home network or VPN too, add `DM_ADMIN_BIND` with the same private address. [Open
the console on a server](create-an-operator-account.md#open-the-console-on-a-server) describes both.

:::warning[The address must exist when Docker starts]
If the address belongs to a tunnel, start the tunnel before Docker. Docker cannot publish a port
on an address the server does not have yet, and the `edge` container then fails to start. After a
reboot, check `docker compose ps`. If `edge` is not up, run `docker compose up -d edge`.
:::

### 3. Get a certificate without opening a port

The install guide lets Caddy fetch certificates from Let's Encrypt, which connects to the server
from the internet to check the name. A private server does not answer that connection, so choose
one of these instead.

**Caddy's own certificate authority.** Add one line to `.env`:

```ini
DM_EDGE_GLOBAL_OPTIONS=local_certs
```

Caddy then signs the certificates itself. A browser accepts them only after its device trusts
Caddy's root certificate. Copy the root certificate out of the running proxy and install it on
each device that will use DossierMD:

```bash
docker compose cp edge:/data/caddy/pki/authorities/local/root.crt dossiermd-root.crt
```

Commands on the server do not trust that root either. Where the install guide and the checklist
check the API with `curl`, give `curl` the root certificate:

```bash
curl --cacert dossiermd-root.crt -fsS https://app.example.com/api/readyz
```

If the server itself cannot resolve the name, add `--resolve app.example.com:443:192.168.1.20`
with the server's private address.

The Android app does not accept such a certificate, because it trusts only the phone's built-in
authorities ([Connect the mobile apps to your server](connect-the-mobile-apps.md)). The web app in
the phone's browser is the alternative.

**A certificate from a public authority, without an open port.** Let's Encrypt can also check a
name through a DNS record, which needs no connection to the server. Caddy's standard image
cannot do this: it needs a Caddy build with the module for your DNS provider. Some tunnel
software issues a certificate for the server's name in the tunnel. If you have a certificate and
key from either source, give them to Caddy with `tls <certificate file> <key file>` in each site
block of your own copy of the Caddyfile, mounted as [Serve DossierMD over
HTTPS](serve-over-https.md#the-edges-caddyfile) describes, with the files mounted beside it. We
do not document a tested setup for either.

## Check it from outside

Do this once after the install, and again after you change the network.

1. Take a phone off your Wi-Fi, so that it uses mobile data. Turn the tunnel off on it.

2. Open `https://app.example.com` in the phone's browser.

   The browser cannot connect. If the sign-in page appears, the installation is on the internet.

3. Find the public address of your home connection or your rented server. On the same phone, open
   `https://<public address>`, `https://<public address>:7402` and `http://<public address>:7400`.

   Neither shows DossierMD. A different page, such as your router's own, is not DossierMD, but
   find out what answers there. The name alone proves little when it resolves only inside your network, so
   test the address too.

4. On a rented server, read the rule list of the provider's firewall. It allows only the port
   your tunnel software needs.

5. On the server, list the published ports:

   ```bash
   docker compose ps
   ```

   Only `edge` (`server` on the quick start) shows entries with `->` in the `PORTS` column. Each
   starts with the private address, except the console's port 7402, which starts with `127.0.0.1`
   unless you set `DM_ADMIN_BIND`. An entry without `->`, such as `5432/tcp`, is not published.

## If you need it on the internet

Follow [Install DossierMD on a server](install-on-a-server.md) as written. Then:

- work through [Check your installation before real data goes in](go-to-production-checklist.md)
  before anyone enters a record
- leave the operator console off the internet, as it is by default, and [open it through an SSH
  tunnel or a VPN](create-an-operator-account.md#open-the-console-on-a-server)
- turn on a passkey or an authenticator app for every account
- update promptly, as below

## Keep it up to date

Nothing in an installation updates DossierMD by itself. You update it by hand, from a release
you have checked:

- [Upgrade to a new release](upgrade.md) gives the steps, including the check of the release's
  signature.
- [Verify a release](../security/verify-a-release.md) explains the signatures and how to check
  the third-party images that Compose pulls.

Watch the [release notes](/release-notes), and upgrade when a release fixes a security problem.
