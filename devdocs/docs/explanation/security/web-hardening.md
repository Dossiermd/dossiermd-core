---
title: "Browser and HTTP hardening"
sidebar_label: "Browser and HTTP hardening"
sidebar_position: 12
description: "The headers, cache rules, Content Security Policy, CORS rules, request limits, rate limits and token handling that protect DossierMD's web traffic."
---

# Browser and HTTP hardening

This page lists what protects DossierMD's traffic between a browser or app and the API: response
headers, cache rules, the Content Security Policy, cross-origin rules, size and rate limits, and how
the web client handles its credentials. It separates what the API sends on its own, which every
installation gets, from what has to be added in front of the web app.

## Headers on every API response

`SecurityHeadersMiddleware` in [`app/main.py`](gh:app/main.py) stamps a baseline on every response,
including error responses ([`_stamp_security_headers`](gh:app/main.py#_stamp_security_headers)):

| Header | Value |
| --- | --- |
| `X-Content-Type-Options` | `nosniff` |
| `X-Frame-Options` | `DENY` |
| `Referrer-Policy` | `no-referrer` |
| `Cache-Control` | `no-store, private`, except on successful health-probe responses |
| `Vary` | `Authorization`; on `/auth/` and `/admin/auth/` also `Origin` and `Cookie`; not on successful health-probe responses |

The first three headers and `Cache-Control` are set only where a handler has not already chosen its
own, so a file response keeps its stricter policy. Two exceptions: on `/auth/` and `/admin/auth/`
`Cache-Control` is always `no-store, private`, and `Vary` values are merged with the handler's own.

### Nothing is cached

Every response is `no-store` unless it is a successful response on a short allowlist of health
probes (`/health`, `/healthz`, `/health/ready`, `/readyz`). The list is an allowlist on purpose: a new endpoint is
uncacheable by default, and forgetting to think about caching fails safe.

The reason is concrete. A response for `/me`, a member list or a medication list is decrypted
health data. With no directive, a browser writes it to its disk cache, where it outlives the
session on a shared computer, and a shared cache may store it too. `private` alone would bar only
shared caches and still allow the browser's copy, so it is paired with `no-store`, not used
instead of it. `Vary: Authorization` stops two accounts colliding on one URL in any cache that
ignores the rest.

### File responses

Downloads and previews of stored files add their own policy
([`app/services/file_safety.py`](gh:app/services/file_safety.py)):

```text
Content-Security-Policy: default-src 'none'; sandbox; frame-ancestors 'none'
X-Content-Type-Options: nosniff
Cache-Control: no-store
```

A file opened directly in a tab cannot run script, load resources or be framed. The uploaded type
is never trusted for this; [Uploaded files, parsing and malware scanning](files-and-scanning.md)
explains how a type is decided.

## The web app's Content Security Policy

The web app's HTML is a static file, so its headers come from whatever serves it, not from the API.
DossierMD generates them at build time from the built `index.html`
([ADR-0048](/adr/0048-enforced-content-security-policy),
[`deploy/edge/browser-policy.mjs`](gh:deploy/edge/browser-policy.mjs)). The build refuses HTML that
contains a CSP `<meta>` tag, an inline event handler or any inline script whose SHA-256 hash is not
in the reviewed list ([`web/browser-policy.reviewed.json`](gh:web/browser-policy.reviewed.json)).
Today that list holds one script, which applies the saved theme before first paint. Headers are the
one owner of the policy.

The policy for the patient app is:

```text
default-src 'none';
script-src 'self' 'wasm-unsafe-eval' 'sha256-…';
connect-src 'self' <the API origin, if separate>;
img-src 'self' data: blob: https://tile.openstreetmap.org;
style-src 'self' 'unsafe-inline';
font-src 'self';
worker-src 'self';
frame-src 'self' blob:;
media-src 'self' blob:;
frame-ancestors 'none'; base-uri 'none'; object-src 'none';
form-action 'self'; upgrade-insecure-requests
```

The same build emits `Cross-Origin-Opener-Policy: same-origin`,
`Cross-Origin-Resource-Policy: same-origin`, `Referrer-Policy: no-referrer`, `X-Frame-Options: DENY`,
`X-Content-Type-Options: nosniff`, `Cache-Control: no-cache`, and a `Permissions-Policy` that allows the camera and microphone only to the app itself (for
scanning and voice) and denies geolocation, payment, USB, serial and Bluetooth. Trusted Types are
declared in report-only mode. The edge's Caddyfile replaces `no-cache` only for the built files under
`/assets/` whose name holds a content hash: they are the same for everyone, carry no health data and
never change, so a browser keeps them for a year. Worker scripts stay `no-cache`, because a worker
runs under the policy its own script arrived with. The operator console gets a stricter variant: no workers, frames, media
or map tiles, and no camera or microphone.

Some choices in that list deserve a reason:

- `'wasm-unsafe-eval'` lets WebAssembly modules run, such as the on-device speech model. It does not
  allow JavaScript `eval`.
- `'unsafe-inline'` applies to styles only. Scripts have no such allowance.
- `tile.openstreetmap.org` serves map tiles for exercise routes. It is the one third-party origin
  the app loads from; fonts and every other asset are served by the app itself
  ([ADR-0035](/adr/0035-no-third-party-requests-from-apps)).

:::warning
The bundled Docker Compose file runs the web app on a development server, which sends none of these
headers. For anything beyond a trial on your own computer, build the web app and serve it behind a
reverse proxy that sends the generated headers. See
[Install DossierMD on a server](../../how-to/self-hosting/install-on-a-server.md).
:::

## API answers on the web app's address

When a reverse proxy serves the web app and the API from one address, the web app's policy
(`script-src 'self'`) also covers the API's paths. If the API were ever taken over, it could then
answer with script that a browser runs as part of the web app. The API serves no script and no web
pages, so the proxy can refuse them without breaking anything. The project's own hosted Caddy configurations do this in a snippet named `api_response_guard`, applied to every
answer passed on from the API:

- `Content-Security-Policy` is replaced with `default-src 'none'; sandbox; frame-ancestors 'none'`,
  so an answer opened as a page cannot run script or act as the web app's origin.
- `X-Content-Type-Options` is set to `nosniff`, and a `Content-Type` that names a script, a web page
  (HTML, XML, SVG) or a stylesheet is replaced with `application/octet-stream`. A browser then
  refuses to run the answer as a script, a worker or a service worker.
- `Service-Worker-Allowed`, `NEL`, `Report-To`, `Reporting-Endpoints` and
  `Content-Security-Policy-Report-Only` are removed. The first would widen a service worker's
  reach. The others name a collector for reports about the web app's address, and a browser keeps
  the `NEL` and `Report-To` ones.

An answer that arrives with no `Content-Type`, or an empty one, is given `application/octet-stream`
too. Otherwise the proxy's compression step would type it by its content, as HTML for example. An
answer with no body, such as a `204` or a redirect, gains that type as well, which has no effect.

File previews and sign-in are unaffected. The web app reads files with `fetch` and shows them from
memory, so it never opens an API address as a page. The types the API serves are never replaced. This protects against the API's answers only. Whoever can change the web app's own
files or the proxy can still change the page.

## Cross-origin requests (CORS)

The API allows cross-origin requests only from the origins in `DM_CORS_ORIGINS`. The default lists
the local development ports of the web app and console on `localhost` and `127.0.0.1`. Credentials
are allowed, so the list must name exact origins; the methods, request headers and exposed headers
are fixed lists in [`app/main.py`](gh:app/main.py). The CORS layer wraps the whole application,
including its error handler, so a browser on an allowed origin can read a `500` instead of seeing an
unexplained network failure.

CORS is not the cross-site request forgery defence. The browser session cookie is
`SameSite=Strict`, and every request that uses it must come from an origin in
`DM_BROWSER_USER_ORIGINS` (or `DM_BROWSER_ADMIN_ORIGINS` for the console) and carry an
`X-DossierMD-CSRF: 1` header, which a cross-site form cannot set
([`app/security/browser_transport.py`](gh:app/security/browser_transport.py)). A request that sends
any of the security headers twice is refused as ambiguous.

## Request size limits

Request bodies are counted before they are parsed, so an oversized or slow body is stopped early.
Ordinary JSON writes are capped at 8 MiB, authentication bodies at 64 KiB (read within 5 seconds),
public link and webhook bodies at 512 KiB, and each upload route at its own file cap plus 1 MiB of
multipart envelope. The full table is in
[Uploaded files, parsing and malware scanning](files-and-scanning.md#limits-on-the-way-in).

## Rate limits and budgets

Limits are kept in Redis and keyed on accounts, sessions, tokens and networks. A network is an IPv4
/32 or IPv6 /64, turned into a keyed HMAC so no raw address is stored.

| Surface | Budget |
| --- | --- |
| Sign-in, factors and re-authentication | Per network, then per account: delays of 2, 10 and 30 seconds after 5, 10 and 20 failures in 15 minutes ([details](authentication-and-sessions.md#failed-attempts-and-throttling)) |
| Opening capability links | Per network, before any lookup |
| AI endpoints (assistant chat, voice transcription and parsing) | Per login: `DM_AI_RATE_PER_MINUTE` (20) and `DM_AI_RATE_PER_DAY` (300) |
| Public API with personal access tokens | Per token: `DM_API_RATE_PER_MINUTE` (60) and `DM_API_RATE_PER_DAY` (5,000) |
| AI assistant connector | Per network, per connection and per family |
| The key service | Per family and in total, enforced inside the key service itself |

An exhausted budget answers `429` with `Retry-After`; the key service's budget answers
`503 kms_busy`, also with `Retry-After`. Authentication limits fail closed: if Redis is
unavailable they answer `503` rather than letting attempts through. The AI and public API limits
fail open without Redis, since they bound cost rather than guessing
([`app/services/ratelimit.py`](gh:app/services/ratelimit.py)).

Network limits are only as good as the client address. `DM_CLIENT_IP_MODE` decides how the server
learns it, and a production server refuses to start until it is set:

- `direct`, the Docker Compose default: the TCP peer address. Forwarding headers are ignored, and
  uvicorn runs with `--no-proxy-headers`. Behind a reverse proxy, every client then shares the
  proxy's address and one budget.
- `caddy`: the address in `X-Forwarded-For`, accepted only from a peer listed in
  `DM_TRUSTED_PROXY_PEERS` (required in this mode) and only when the header has exactly one
  value. The proxy must replace the header, not append to it.
- `unverified_proxy`: no address counts as verified, so per-network limits do not apply and audit
  rows carry no address.

See the [configuration reference](../../reference/configuration.md).

## Credentials in the web client

- The refresh credential is an `HttpOnly` cookie, `SameSite=Strict` and scoped to `/`; script on
  the page cannot read it. With `DM_BROWSER_COOKIE_MODE=secure` (the default) it is named with the
  `__Host-` prefix and marked `Secure`. The `loopback` mode drops both for plain-HTTP development
  and is refused outside `DM_ENVIRONMENT=development` or on non-loopback origins.
- The web client always uses this browser transport and has no fallback, and the server offers it
  only with `DM_SESSION_MODE=enforce`. In `prepare` mode, the default in `.env.example`, web
  sign-in fails with `503 session_not_enabled` (see
  [two session modes](authentication-and-sessions.md#two-session-modes)).
- The access token lives in page memory. It is never written to `localStorage` or
  `sessionStorage`. Tabs coordinate refreshes through a `BroadcastChannel` and a Web Lock, so two
  tabs do not spend the same refresh credential
  ([`shared/src/browserSession.ts`](gh:shared/src/browserSession.ts)). Tokens left in storage by an
  older version are read once, deleted and exchanged. In a zero-standing-key family the family's
keys are a separate matter: a shared worker holds them in memory, and the key that protects them
across a reload is split into a share in `sessionStorage` and a non-extractable key in IndexedDB
(see
[family keys on the device](devices-and-offline-data.md#family-keys-on-the-device)).
- Local drafts are cleared at every session boundary. The few keys that can hold health data
  (an unfinished workout, journal and questionnaire drafts, chart-overlay choices that name a
  person and a series, recent share recipients) are removed whenever a session starts or ends ([`web/src/lib/api.ts`](gh:web/src/lib/api.ts)). Preferences such as the theme, and
  a random device id, stay; the device id carries no content.
- Link tokens never touch a server-visible URL. Mailed and copied links carry their token in the
  fragment, which the app reads and removes from history before it does anything else (see
  [how a link is opened](sharing-and-links.md#how-a-link-is-opened)).

### The one credential in a query string

Live updates use Server-Sent Events, and the browser's `EventSource` cannot send an `Authorization`
header. So the app first asks, with its normal bearer token, for a ticket (`POST /events/ticket`),
then opens `GET /events?ticket=…` ([ADR-0050](/adr/0050-one-use-live-update-tickets),
[`app/services/sse_tickets.py`](gh:app/services/sse_tickets.py)). The ticket is 32 random bytes,
stored only as a hash, bound to the session and device that minted it, and accepted once within 60
seconds. It authorises nothing but opening that one stream. An open stream rechecks the session and
memberships before forwarding any update and on each 20-second heartbeat, so a revoked session or
a removed family stops it. `?token=` and any JWT are refused on that route
([`app/api/events.py`](gh:app/api/events.py)). No other API endpoint accepts a credential in the
URL. OAuth authorization codes are the one other credential in a query string, as OAuth requires:
a health service returns its single-use code to a web-app page, which posts it to the API, and
DossierMD returns one to an AI assistant's redirect address.

### Logs

The API logs route templates, not full paths or query strings, and uvicorn runs with
`--no-access-log`, so a ticket or an id in a URL does not reach the application's logs. A reverse
proxy in front keeps its own access log; configure it not to record query strings.

## Limits

- Headers on the HTML are the deployer's job. The API protects its own responses; the policy for
  the web app's page depends on the server that serves it.
- Neither the API nor the generated header policy sends `Strict-Transport-Security`. The edge's
  Caddyfile ([`deploy/edge/Caddyfile`](gh:deploy/edge/Caddyfile)) adds it, for one year and
  without `includeSubDomains` or `preload`. If you run your own proxy, add it there.
- Styles allow inline attributes. An injected style cannot run script, but it can change what a
  page looks like.
- Map tiles are fetched from OpenStreetMap. Viewing a route map tells the tile server which area
  was viewed and from which address.
- A rate limit keyed on networks is shared by everyone behind one address. A busy household or
  office network shares one budget, and a proxy that is not declared makes every client share one.
