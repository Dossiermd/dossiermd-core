---
title: "Find your API address"
sidebar_label: "Find your API address"
sidebar_position: 1
description: "Work out the base address of the public API for your installation, check that it answers, and fix a reverse proxy that hides it."
---

# Find your API address

Every public API call goes to one base address: the address where you sign in to DossierMD,
followed by `/api/v1`. This guide finds that address, checks it, and fixes the reverse proxy if
it does not answer. Do this before you set up a script, Home Assistant or an AI assistant.

## Work out the address

| Where DossierMD runs | Base address |
| --- | --- |
| A server you sign in to at `https://dossiermd.example.com` | `https://dossiermd.example.com/api/v1` |
| The local stack from [Run DossierMD on your computer](../../tutorials/run-locally.md) | `http://localhost:7400/api/v1` |

On the local stack, use the API's own port, 7400. The web app's development server on port 7401
forwards `/api` to the API but removes that prefix, so `http://localhost:7401/api/v1/...` answers
`404`.

## Check that it answers

1. Call `whoami` with no token:

   ```bash
   curl -s -i https://dossiermd.example.com/api/v1/whoami
   ```

2. Read the status line and the body.

   If you see `401` and this body, the address is right:

   ```json
   {"error":{"code":"unauthorized","message":"missing or invalid API token"}}
   ```

   If you see `404` and `{"detail":"Not Found"}`, the reverse proxy removed the `/api` prefix
   before the request reached the public API. Fix the proxy as below.

   If you see an HTML page, the request reached the web app rather than the API. Check that the
   proxy sends `/api/` paths to the API.

## Fix a Caddy proxy that removes the prefix

The edge's Caddyfile ([`deploy/edge/Caddyfile`](gh:deploy/edge/Caddyfile)), which
[Install DossierMD on a server](../self-hosting/install-on-a-server.md) runs, uses
`handle_path /api/*`. That removes `/api` from every path, which is what the apps expect. The
public API is mounted at `/api/v1` inside the API, so its requests need the prefix back. That
Caddyfile has both rules below. If you run your own proxy configuration, add them.

1. In your Caddyfile, make the patient site's `handle_path` block read like this:

   ```text
   handle_path /api/* {
   	@publicv1 path /v1 /v1/*
   	rewrite @publicv1 /api{path}
   	reverse_proxy api:8000
   }
   ```

   The rewrite gives back the prefix only to `/api/v1` requests. Every other API path is
   unchanged.

2. If people will connect a hosted AI assistant, such as Claude or ChatGPT, also add this block
   to the same site, before the `handle_path` block:

   ```text
   @oauth_discovery path /.well-known/oauth-authorization-server* /.well-known/oauth-protected-resource*
   handle @oauth_discovery {
   	reverse_proxy api:8000
   }
   ```

   A hosted assistant reads these discovery documents from the root of your address before it
   signs in. Without this block, the web app answers them with its own page.

3. Restart the proxy:

   ```bash
   docker compose restart edge
   ```

4. Run the check in [Check that it answers](#check-that-it-answers) again.

   You see `401` and the `unauthorized` body.

If you use a different reverse proxy, apply the same two rules: send `/api/v1/...` to the API
with the `/api` prefix kept, and send the two `/.well-known/oauth-...` paths to the API
unchanged.

## Related

- [Make your first API call](../../tutorials/first-api-call.mdx) uses the local address.
- [The HTTP API reference](/reference/api/dossiermd-api) lists every operation under `/api/v1`.
