---
title: "Serve DossierMD over HTTPS"
sidebar_label: "Serve over HTTPS"
sidebar_position: 1.2
description: "What DossierMD needs from the reverse proxy in front of it: TLS, the /api path, forwarded addresses, matching origins, upload sizes and streamed responses."
---

# Serve DossierMD over HTTPS

DossierMD does not terminate TLS itself. A reverse proxy in front of it holds the certificate,
serves the built web app and the operator console, and passes API calls to the `api` container.
[Install DossierMD on a server](install-on-a-server.md) sets this up with Caddy. This guide lists
what the proxy must do, so you can check that setup, extend it, or use another proxy.

## Why HTTPS is required

Production refuses to start without HTTPS addresses for the browser origins and the sign-in
issuers. The browser enforces the rest:

- Sign-in cookies are named with the `__Host-` prefix and set with `Secure`, `HttpOnly`,
  `SameSite=Strict` and `Path=/`. A browser stores a `__Host-` cookie only from an HTTPS page
  ([`cookie_names`](gh:app/security/browser_transport.py#L66)).
- Passkeys work only on a secure origin with a domain name.
- The operator console's origin must be `https://` with a domain name, not an IP address.

You need a DNS name for the web app and one for the console. The examples use `app.example.com` and
`admin.example.com`.

## Serve each app and its API from one origin

The built web app and the console call the API at the relative path `/api`. The API itself serves
its routes from the root, such as `/readyz` and `/auth/login`. So the proxy:

1. serves the built app on `https://app.example.com/`
2. sends `https://app.example.com/api/…` to the API with the `/api` prefix removed
3. does the same for the console on `https://admin.example.com/`

Because the cookies are `SameSite=Strict`, keep this one-origin layout. An API on a different
site from the app would not receive the sign-in cookies.

### Two paths that need their own rule

Two parts of the API live under paths that the prefix rule above would break:

| Path at the proxy | Path the API expects | Used by |
| --- | --- | --- |
| `/api/v1/…` | `/api/v1/…` | The public API for personal access tokens and the AI assistant connector |
| `/.well-known/oauth-authorization-server…`, `/.well-known/oauth-protected-resource…` | the same | AI assistants that discover how to sign in to the connector |

The API mounts the public API at `/api/v1` ([`app/main.py`](gh:app/main.py)) and serves the OAuth
discovery documents at the site root ([`app/api/wellknown_oauth.py`](gh:app/api/wellknown_oauth.py)).
After the proxy removes `/api`, a request for `/api/v1/…` arrives as `/v1/…` and gets a 404, so put
the prefix back for that path.

### Paths the proxy refuses

Some paths reach the API through the prefix rule but are not for this address, so refuse them with
`404` before any other rule:

| Path at the proxy | Why it is refused |
| --- | --- |
| `/api/admin…` on the web app's name | The console's API. It keeps its own sign-in, but only the console's name needs to reach it. |
| `/api/v1…` on the console's name | The console never uses the public API. |
| `/api/docs…`, `/api/redoc…`, `/api/openapi.json…`, and the same under `/api/v1` | The API's generated documentation. The API refuses these itself; the proxy refuses them first. |
| `/api/api/v1…` | A second address for the public API. The public API has one address, `/api/v1`. |

### The recovery service's public links

The optional [72-hour recovery service](../../reference/configuration.md#72-hour-recovery-service)
emails cancel and veto links that open the web app, which then calls
`/recovery-hsm/public/…`. Send that path to `http://recovery-hsm:8003` with `/recovery-hsm`
removed, and nothing else: the service's other paths are for the API and the worker only. The proxy
reaches the service on the `recovery_cancel_internal` network, so join it to that network as well
as `default`.

## A Caddy example

This is the site block for the web app from [the install
guide](install-on-a-server.md#4-write-the-caddyfile). It carries the two paths above. Keep the
`import` lines and the `admin.example.com` block from that guide as they are.

```text
app.example.com {
	@refused path /api/admin /api/admin/* /api/v1/docs /api/v1/docs/* /api/v1/redoc /api/v1/redoc/* /api/v1/openapi.json /api/v1/openapi.json/* /api/docs /api/docs/* /api/redoc /api/redoc/* /api/openapi.json /api/openapi.json/* /api/api/v1 /api/api/v1/*
	handle @refused {
		respond 404
	}
	@oauth_discovery path /.well-known/oauth-authorization-server* /.well-known/oauth-protected-resource*
	handle @oauth_discovery {
		reverse_proxy api:8000
	}
	handle_path /recovery-hsm/public/* {
		rewrite * /public{path}
		reverse_proxy recovery-hsm:8003
	}
	handle_path /api/* {
		@publicv1 path /v1 /v1/*
		rewrite @publicv1 /api{path}
		reverse_proxy api:8000
	}
	handle {
		import patient_html_headers
		root * /srv/web
		try_files {path} /index.html
		file_server
	}
	header Strict-Transport-Security "max-age=31536000"
}
```

Caddy tries the five `handle` blocks in the order shown and uses the first that matches; `caddy adapt`
confirms this for the block above. The project's own edge proxy uses the same rewrite. After you
change the Caddyfile, recreate the proxy so that it reads the new file:

```bash
docker compose up -d --force-recreate edge
```

Check the public API through the proxy. Without a token it refuses you, but the answer comes from
the API:

```bash
curl -s -o /dev/null -w '%{http_code}\n' https://app.example.com/api/v1/whoami
```

You see `401`. A `404` means the rewrite is missing.

## Forwarded client addresses

The API is started with `--no-proxy-headers` (see the [`Dockerfile`](gh:Dockerfile)), so uvicorn
ignores every forwarding header. DossierMD then reads the client's address itself, in one place
([`client_identity`](gh:app/services/ratelimit.py#L50)), according to `DM_CLIENT_IP_MODE`. The
address is used for per-network rate limits and for the location line in sign-in alerts.

| `DM_CLIENT_IP_MODE` | What the API uses |
| --- | --- |
| `direct` | The address of the connection. Forwarding headers are ignored. |
| `caddy` | The `X-Forwarded-For` header, only when the connection comes from a peer listed in `DM_TRUSTED_PROXY_PEERS` and the header holds exactly one address. Otherwise no address. |
| `unverified_proxy` | No address. Per-network rate limits do not apply, and sign-in alerts say "IP unavailable". |

The name `caddy` describes the rule, not the product: any proxy that meets it works. For a proxy
that runs as a Compose service, name the service:

```ini
DM_CLIENT_IP_MODE=caddy
DM_TRUSTED_PROXY_PEERS=service:edge
```

`DM_TRUSTED_PROXY_PEERS` also takes exact IP addresses and narrow CIDR ranges, comma-separated. It
refuses whole private ranges such as `10.0.0.0/8` and `192.168.0.0/16`
([`parse_peer_specs`](gh:app/services/proxy_peers.py#L57)). A `service:` name is looked up in DNS
again every 30 seconds, so a recreated proxy container keeps working.

The proxy must replace `X-Forwarded-For` with the client's address, not append to it. A header with
two addresses gives the API no address at all. Caddy replaces it by default.

### A proxy in front of the edge

With a CDN or another proxy in front of Caddy, every connection reaches Caddy from that proxy, so by
default every visitor gets the proxy's address: they share one rate-limit budget, and sign-in
alerts name the proxy. Tell Caddy which addresses belong to that proxy, so it takes the visitor's
address from the proxy's `X-Forwarded-For`. Add a global options block at the top of the
Caddyfile, with the ranges your provider publishes in place of the example:

```text
{
	servers {
		trusted_proxies static 203.0.113.0/24 2001:db8::/32
		trusted_proxies_strict
	}
}
```

Then make each `reverse_proxy api:8000` line send that one address on, because once a proxy is
trusted Caddy appends to the header instead of replacing it:

```text
reverse_proxy api:8000 {
	header_up X-Forwarded-For {client_ip}
}
```

Trust only the proxy's own ranges. An address listed there can claim to be any visitor.

:::warning[Only the proxy may reach the API]
In `caddy` mode, anything that can connect to the API from a trusted peer address can claim any
client address. Remove the API's published port, as the install guide's override does with
`ports: !reset []`, so that only the proxy reaches it.
:::

The API ignores `X-Forwarded-Proto`, `X-Forwarded-Host` and `Forwarded`. It builds every link in
emails and share pages from `DM_WEB_BASE_URL`, never from the request.

## Origins that must match your hostnames

Every address a browser uses must appear exactly in the settings. An origin is `https://` and a
host, with no path and no trailing slash.

| Setting | Value for the example |
| --- | --- |
| `DM_WEB_BASE_URL` | `https://app.example.com` |
| `DM_BROWSER_USER_ORIGINS` | `["https://app.example.com"]` |
| `DM_BROWSER_ADMIN_ORIGINS` | `["https://admin.example.com"]` |
| `DM_ADMIN_CONSOLE_ORIGIN` | `https://admin.example.com` |
| `DM_CORS_ORIGINS` | `["https://app.example.com","https://admin.example.com"]` |
| `DM_WEBAUTHN_RP_ID` | `app.example.com` |
| `DM_WEBAUTHN_ORIGINS` | `https://app.example.com` |
| `DM_AUTH_USER_ISSUER`, `DM_AUTH_ADMIN_ISSUER` | `https://app.example.com`, `https://admin.example.com` |

The API compares the browser's `Origin` header with `DM_BROWSER_USER_ORIGINS` (or the admin list)
on every browser sign-in and session request, and refuses a request that carries the `Origin`, `Cookie` or
`Authorization` header twice ([`require_browser_origin`](gh:app/security/browser_transport.py#L73)).
Pass these headers through unchanged. A mismatch shows up as `csrf_failed`; see
[Troubleshooting](troubleshooting.md#sign-in-fails-with-csrf_failed).

:::warning[Choose the hostnames before people add passkeys]
Passkeys are bound to `DM_WEBAUTHN_RP_ID`, and operator passkeys to the console's origin. Changing
either later stops every existing passkey from working.
:::

[Configure your installation](configure.md#public-addresses) describes each setting.

## Upload sizes

The API refuses over-sized requests itself, with a JSON `413`. The proxy must allow at least the
largest body the API accepts, or people see the proxy's own error instead:

| Upload | API limit |
| --- | --- |
| A document | `DM_MAX_UPLOAD_MB` (default 25 MB) plus 1 MiB |
| A `.zip` collection | `DM_MAX_UNPACKED_MB` (default 100 MB) plus 1 MiB |
| A portable archive, only with `DM_ARCHIVE_IMPORT_ENABLED=true` | Much larger, derived from `DM_MAX_ARCHIVE_MB` |

Caddy sets no request body limit by default. Other proxies often do. nginx, for example, allows
1 MB unless you raise `client_max_body_size`. The full list of API limits is in [Uploaded files,
parsing and malware scanning](../../explanation/security/files-and-scanning.md#limits-on-the-way-in).

## Streamed responses

DossierMD uses no WebSockets. Two responses are Server-Sent Events, with the type
`text/event-stream`:

- the live-update stream at `/events`, which sends a keep-alive comment every 20 seconds
- the assistant's streamed answers

Both responses carry `X-Accel-Buffering: no`, which nginx honours. Caddy flushes event streams as
they arrive without configuration. For another proxy, turn off response buffering for these
responses, and allow an idle read of more than 20 seconds.

## Proxy access logs

The live-update stream opens with a one-use ticket in the query string (`/events?ticket=…`). The
API never logs paths or query strings, but a proxy keeps its own access log. Configure it not to
record query strings. Caddy writes no access log unless you add the `log` directive.
[Browser and HTTP hardening](../../explanation/security/web-hardening.md) explains the API's side.

## Browser security headers

The web app and the console build write their Content Security Policy and other page headers to
`dist-policy/` beside each `dist/`: `browser-policy.caddy` as a Caddy snippet, and
`browser-policy.json` with the same values for other proxies. Set those headers on the HTML pages.
The API sets its own security headers on API responses.

The API does not send `Strict-Transport-Security`; the proxy does. The install guide's Caddyfile
sets `Strict-Transport-Security: max-age=31536000` on both names, so browsers refuse plain HTTP to
them for a year. Set the same header if you use another proxy.
