---
title: "Connect an AI assistant"
sidebar_label: "Connect an AI assistant"
sidebar_position: 6
description: "Turn on the patient MCP connector, then connect Claude Code, Claude Desktop, or a hosted assistant such as Claude or ChatGPT to one family's records."
# MDX, for the sign-in sequence diagram (src/components/sequence/).
mdx:
  format: mdx
---

import { Diagram } from "@site/src/components/diagram";
import { Sequence, Lane, Message, Note, Phase } from "@site/src/components/sequence";

# Connect an AI assistant

The patient connector lets an AI assistant read a family's records over the Model Context
Protocol (MCP), and, if you allow it, add readings, doses and calendar entries after you confirm
each one. This guide turns the connector on and connects an assistant.

:::warning[The assistant's provider sees what it reads]
DossierMD runs no model for the connector. The assistant you connect sends what it reads to its
own provider. The consent page names the host the data goes to. Read
[the assistant connector](../../explanation/security/ai-and-data-egress.md#the-assistant-connector-mcp)
before you turn it on for a family.
:::

What the connector can and cannot reach, and how it keeps private items out, is explained in
[The public API and MCP servers](../../explanation/architecture/public-api-and-mcp.md#the-patient-connector).

## Turn the connector on (operator)

Skip this part if your operator has already done it.

1. Check that the server answers on `/api/v1`, as in
   [Find your API address](find-your-api-address.md). The connector's address is
   `/api/v1/mcp` on the same server.
2. If people will use a hosted assistant, check that the proxy also sends the
   `/.well-known/oauth-...` paths to the API, as in the same guide. The server must also be
   reachable from the internet, because the assistant's provider connects to it. We strongly advise
   against that for a self-hosted server: use an assistant on your own computer instead, such as
   Claude Code or Claude Desktop.
3. Check that `DM_WEB_BASE_URL` is the address people sign in at. The connection address and the
   sign-in links are built from it.
4. In the operator console, open **Feature flags**.
5. Find `mcp_connector`. Switch its default on, or edit it and allow only the families that
   should have it.

   The console asks you to confirm with your passkey.

6. Leave `public_api` on. The connector needs both flags.

The flag is off by default. While it is off everywhere, the connector's sign-in routes answer
`404`. While it is off for a family, that family's connections answer `404`.

## Open the AI assistants page

1. In the web app, open **Settings**, then the **Advanced** section.
2. On the **AI assistants** card, select **Open AI assistants**.

   The page shows the **Connection address**, ending in `/api/v1/mcp`.

If there is no **AI assistants** card, the connector is off for your family.

## Connect Claude Code

Claude Code connects to the address directly, with a token in a header.

1. Select **Create a token**.
2. In **Name**, type what will use it, for example `Claude Code on my laptop`.
3. Under **Access**, choose **Read only**, or **Read and add entries**.
4. Under **Expires**, choose 30 days, 90 days or a year.
5. Select **Create token**, then confirm it's you with your password or a passkey.

   The page shows **Your new token**, which starts with `dmc_`, and a **Claude Code command**.

:::warning[The token is shown once]
Copy it now. Anyone with the token can read the family's records until it expires or you
disconnect it.
:::

6. Copy the **Claude Code command** and run it in a terminal. It has this form:

   ```bash
   claude mcp add --transport http dossiermd 'https://dossiermd.example.com/api/v1/mcp' \
     --header 'Authorization: Bearer dmc_your-token'
   ```

   The app shows the command only when the server's address is a plain `https://` address and
   the token has only letters, digits and `.`, `_`, `~`, `-`, and it quotes both, so the shell
   runs nothing in them.

7. Select **Done, I've saved it**.
8. In Claude Code, ask who is in your family.

   Claude Code asks to use the connector's `list_people` tool, then answers with the names. On the AI
   assistants page, the connection is listed under **Connected assistants** with the time it was
   last used.

On the local stack from [Run DossierMD on your computer](../../tutorials/run-locally.md), the page
shows an address on port 7401, which does not forward `/api/v1`. Use
`http://localhost:7400/api/v1/mcp` in the command instead.

## Connect Claude Desktop

Claude Desktop can only start local programs, so it runs a small relay script that forwards each
message to the connector.

1. Save [`dossiermd_mcp_bridge.py`](gh:integrations/mcp/dossiermd_mcp_bridge.py) somewhere it will
   stay. It needs Python 3.9 or later and nothing else.
2. Create a token as in steps 1 to 5 of [Connect Claude Code](#connect-claude-code).
3. Copy the **Claude Desktop config** the page shows. It has this form:

   ```json
   {
     "mcpServers": {
       "dossiermd": {
         "command": "python3",
         "args": ["/path/to/dossiermd_mcp_bridge.py"],
         "env": {
           "DOSSIERMD_MCP_URL": "https://dossiermd.example.com/api/v1/mcp",
           "DOSSIERMD_MCP_TOKEN": "dmc_your-token"
         }
       }
     }
   }
   ```

4. Replace `/path/to/dossiermd_mcp_bridge.py` with where you saved the script.
5. Add the `dossiermd` entry to Claude Desktop's configuration file, then restart Claude Desktop.
   Claude Desktop's own documentation says where the file is.

The relay refuses an `http://` address unless it is on your own computer, and never follows a
redirect, so the token goes only to the address you gave it.

:::warning[The token is stored in plain text]
The configuration file holds the token. Keep the file private. If the computer is lost, disconnect
the token on the AI assistants page.
:::

## Connect a hosted assistant

Hosted assistants such as Claude or ChatGPT sign in to DossierMD instead of using a token.

1. In the assistant, add a custom connector and paste the **Connection address**.
2. Follow the assistant's prompt to sign in to DossierMD.

   DossierMD shows a consent page titled **Connect** and the assistant's name. Its first line is
   **Your data will go to** and the host the assistant sends data to. The assistant's name is
   whatever it calls itself; the host is the part you can check.

3. If you belong to more than one family, choose the family.
4. Under **Access**, choose **Read only**, or **Read and add entries**.
5. Select **Allow**, then confirm it's you with your password or a passkey.

   The assistant reports that it is connected. On the AI assistants page, the connection is listed
   under **Connected assistants**.

To refuse, select **Don't allow**. Nothing is connected.

### What happens when a hosted assistant signs in

DossierMD is the OAuth 2.1 authorization server for its own connector. The diagram shows every
request between the assistant's provider, your browser and DossierMD, from the first refused call
to the first call with a token. Select a message to see the request or response and what the
server did, or choose **Show all**. If a step fails for you, the message that fails tells you
where to look: a `404` on a discovery document means the flag is off or the proxy does not pass
`/.well-known/oauth-...` to the API.

<Diagram
  title="A hosted assistant signs in"
  caption="OAuth 2.1 with PKCE against the patient connector at /api/v1/mcp, on a server at dossiermd.example.com. The assistant's provider is Claude here; ChatGPT follows the same steps."
>

<Sequence>

<Lane id="assistant" label="Assistant" sub="the provider's servers" shape="service" />
<Lane id="browser" label="Browser" sub="you, signed in" shape="actor" />
<Lane id="api" label="DossierMD" sub="API and web app" shape="service" focus />

<Phase label="Discovery" />

<Message part="probe" from="assistant" to="api" label="POST /api/v1/mcp" title="The assistant calls the connector without a token">

You pasted the connection address into the assistant. Its provider calls it with no token, to
learn how to sign in.

```text
POST /api/v1/mcp HTTP/1.1
Host: dossiermd.example.com
Content-Type: application/json
```

```json
{"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}}
```

</Message>

<Message part="challenge" from="api" to="assistant" label="401 invalid_token" response title="The refusal names the discovery document">

The connector refuses every call without a valid token with the same `401`. Its
`WWW-Authenticate` header gives the address of the connector's metadata.

```text
HTTP/1.1 401 Unauthorized
WWW-Authenticate: Bearer resource_metadata="https://dossiermd.example.com/.well-known/oauth-protected-resource/api/v1/mcp"
Cache-Control: no-store
```

```json
{"error": "invalid_token", "error_description": "invalid, expired or revoked token"}
```

</Message>

<Message part="resource" from="assistant" to="api" label="GET /.well-known/oauth-protected-resource/api/v1/mcp" title="The assistant reads the connector's metadata">

The discovery documents are served at the root of the address, not under `/api`. The bare
`/.well-known/oauth-protected-resource` answers the same document.

```text
GET /.well-known/oauth-protected-resource/api/v1/mcp HTTP/1.1
Host: dossiermd.example.com
```

While the `mcp_connector` flag is off for every family, this answers `404`.

</Message>

<Message part="resource-doc" from="api" to="assistant" label="200 resource metadata" response title="The connector names its authorization server">

```json
{"resource": "https://dossiermd.example.com/api/v1/mcp",
 "authorization_servers": ["https://dossiermd.example.com/api/v1/oauth"],
 "scopes_supported": ["mcp:read", "mcp:write"],
 "bearer_methods_supported": ["header"]}
```

Both addresses are built from `DM_WEB_BASE_URL`, which is why that setting must be the address
people sign in at.

</Message>

<Message part="server" from="assistant" to="api" label="GET /.well-known/oauth-authorization-server/api/v1/oauth" title="The assistant reads the authorization server's metadata">

```text
GET /.well-known/oauth-authorization-server/api/v1/oauth HTTP/1.1
Host: dossiermd.example.com
```

The bare `/.well-known/oauth-authorization-server` answers the same document.

</Message>

<Message part="server-doc" from="api" to="assistant" label="200 server metadata" response title="The server lists its endpoints and rules">

```json
{"issuer": "https://dossiermd.example.com/api/v1/oauth",
 "authorization_endpoint": "https://dossiermd.example.com/api/v1/oauth/authorize",
 "token_endpoint": "https://dossiermd.example.com/api/v1/oauth/token",
 "registration_endpoint": "https://dossiermd.example.com/api/v1/oauth/register",
 "revocation_endpoint": "https://dossiermd.example.com/api/v1/oauth/revoke",
 "code_challenge_methods_supported": ["S256"],
 "token_endpoint_auth_methods_supported": ["none"],
 "client_id_metadata_document_supported": true, …}
```

Every client is public: it has no secret, and PKCE with `S256` binds each code to the client that
asked for it. The code is [`wellknown_oauth.py`](gh:app/api/wellknown_oauth.py).

</Message>

<Phase label="Registration" />

<Message part="register" from="assistant" to="api" label="POST /api/v1/oauth/register" title="The assistant registers itself">

The assistant registers as a client (RFC 7591), giving its name and where to send you back.

```text
POST /api/v1/oauth/register HTTP/1.1
Content-Type: application/json
```

```json
{"client_name": "Claude",
 "redirect_uris": ["https://claude.ai/api/mcp/auth_callback"],
 "token_endpoint_auth_method": "none",
 "grant_types": ["authorization_code", "refresh_token"],
 "response_types": ["code"]}
```

A redirect address must be `https`, or `http` on your own computer. An assistant that publishes a
client metadata document skips this step: its `client_id` is the `https` address of that
document, which the server fetches at the next step.

</Message>

<Message part="client" from="api" to="assistant" label="201 client_id" response title="The server stores the client and returns its id">

```text
HTTP/1.1 201 Created
Cache-Control: no-store
```

```json
{"client_id": "dcr_Xb7…", "client_name": "Claude",
 "redirect_uris": ["https://claude.ai/api/mcp/auth_callback"],
 "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"],
 "token_endpoint_auth_method": "none", "client_id_issued_at": 1795132800}
```

</Message>

<Phase label="Consent" />

<Message part="authorize" from="browser" to="api" label="GET /api/v1/oauth/authorize?…" title="The assistant sends your browser to sign in">

The assistant opens this address in your browser. It keeps the PKCE verifier and sends only its
SHA-256 hash, the `code_challenge`. The query is shown decoded and split across lines.

```text
GET /api/v1/oauth/authorize?response_type=code
    &client_id=dcr_Xb7…
    &redirect_uri=https://claude.ai/api/mcp/auth_callback
    &code_challenge=E9Melhoa2Owv…&code_challenge_method=S256
    &resource=https://dossiermd.example.com/api/v1/mcp
    &scope=mcp:read mcp:write&state=af0ifjsldkj HTTP/1.1
```

The server checks the client and that the redirect address is exactly one it registered, then
PKCE, the `resource` (the connector's own address) and the scope. A refusal is a JSON error on
this page; the server never redirects an error back to the assistant.

</Message>

<Message part="park" from="api" to="browser" label="302 /connect/authorize" response title="The server holds the request and opens the consent page">

The server keeps the checked request in Redis for 10 minutes under a random handle, and sends the
browser to the web app's consent page with that handle.

```text
HTTP/1.1 302 Found
Location: https://dossiermd.example.com/connect/authorize?request=q3Vb…
Cache-Control: no-store
```

</Message>

<Note part="consent" on="browser" label="You choose, select Allow and confirm" title="You decide on the consent page">

The web app reads the held request with `GET /api/me/mcp/authorize/{handle}`, using your own
sign-in. The page shows the assistant's name, the host it sends data to, the access it asked for
and your families. You choose the family and the access, select **Allow**, and confirm it's you
with your password or a passkey. If you are not signed in, the page asks you to sign in first and
then comes back.

</Note>

<Message part="decide" from="browser" to="api" label="POST /api/me/mcp/authorize/…" title="The web app sends your decision">

```text
POST /api/me/mcp/authorize/q3Vb… HTTP/1.1
X-Step-Up-Token: <proof from the password or passkey step>
Content-Type: application/json
```

```json
{"family_id": "5c1e…", "scope": "write", "approve": true}
```

The request goes with your own sign-in, and the `X-Step-Up-Token` from the confirmation step.

Write access is refused with `422` `scope_exceeds_request` if the assistant asked for read only,
and with `403` `role_read_only` if you can only view that family. Without a recent confirmation
the answer is `428` and the page asks you again. **Don't allow** sends `"approve": false` instead.

</Message>

<Message part="code" from="api" to="browser" label="200 redirect_to" response title="The server creates the connection and a one-time code">

The server spends the held request, creates the connection, and records the name you saw:
"Claude (claude.ai)". It stores a code, by its hash, for 60 seconds.

```json
{"redirect_to": "https://claude.ai/api/mcp/auth_callback?code=hK2p…&state=af0ifjsldkj"}
```

For **Don't allow**, `redirect_to` carries `error=access_denied` and the `state` instead.

</Message>

<Message part="callback" from="browser" to="assistant" label="GET …/auth_callback?code=…" title="The browser goes back to the assistant">

The web app checks the address and sends the browser there. The assistant checks that `state` is
the value it sent.

```text
GET /api/mcp/auth_callback?code=hK2p…&state=af0ifjsldkj HTTP/1.1
Host: claude.ai
```

</Message>

<Phase label="Token" />

<Message part="exchange" from="assistant" to="api" label="POST /api/v1/oauth/token" title="The assistant exchanges the code for tokens">

The body is a form, not JSON.

```text
POST /api/v1/oauth/token HTTP/1.1
Content-Type: application/x-www-form-urlencoded

grant_type=authorization_code&code=hK2p…&code_verifier=dBjftJeZ4CVP…
&client_id=dcr_Xb7…&redirect_uri=https://claude.ai/api/mcp/auth_callback
&resource=https://dossiermd.example.com/api/v1/mcp
```

The server removes the code as it reads it, so a code works once. It checks the client, the
redirect address, the `resource`, and that the SHA-256 hash of `code_verifier` is the challenge
from the authorization request.

</Message>

<Message part="tokens" from="api" to="assistant" label="200 access_token" response title="The server issues an access token and a refresh token">

```text
HTTP/1.1 200 OK
Cache-Control: no-store
Pragma: no-cache
```

```json
{"access_token": "dma_…", "token_type": "Bearer", "expires_in": 3600,
 "refresh_token": "dmr_…", "scope": "mcp:read mcp:write"}
```

The access token lasts an hour, the refresh token 30 days. The server stores only their hashes. In a zero-standing-key family it also stores a copy of the family's standard key that only the token can unwrap, never the key of private items ([ADR-0060](/adr/0060-tno-metadata-and-connector-limits)).
Each refresh returns a new pair and ends the old one; a refresh token used twice ends the whole
connection. The code is [`oauth.py`](gh:app/services/mcp_connector/oauth.py).

</Message>

<Phase label="First call" />

<Message part="call" from="assistant" to="api" label="POST /api/v1/mcp · Bearer dma_…" title="The assistant calls the connector with the token">

```text
POST /api/v1/mcp HTTP/1.1
Authorization: Bearer dma_…
Content-Type: application/json
```

```json
{"jsonrpc": "2.0", "id": 1, "method": "initialize",
 "params": {"protocolVersion": "2025-06-18", "capabilities": {}}}
```

The server looks the token up by its hash, checks that the connection is live and that the
`public_api` and `mcp_connector` flags are on for the family, then applies the connector's rate
limits.

</Message>

<Message part="ready" from="api" to="assistant" label="200 initialize result" response title="The connector answers">

```json
{"jsonrpc": "2.0", "id": 1,
 "result": {"protocolVersion": "2025-06-18",
            "capabilities": {"tools": {"listChanged": false}, "prompts": {"listChanged": false}, …},
            "serverInfo": {"name": "dossiermd", "version": "1.0.0"},
            "instructions": "…"}}
```

Next the assistant asks for `tools/list` and calls tools such as `list_people`, each with the
same header. When the hour is up, it gets the `401` from the start of the diagram and refreshes
the token at `POST /api/v1/oauth/token` with `grant_type=refresh_token`.

</Message>

</Sequence>

</Diagram>

Claude Code and Claude Desktop skip all of this. They send the `dmc_` token you created as
`Authorization: Bearer dmc_…` on every call, as in the last two messages.

## Add entries through an assistant

With write access, the assistant can log a reading, log a dose or add a calendar event. Each write
happens in two steps: the assistant first shows you the entry, and saves it only after you confirm.
Readings an assistant adds are labelled with the source **Assistant** and the assistant's name.

## Disconnect an assistant

1. On the AI assistants page, find the connection under **Connected assistants**.
2. Select **Disconnect**, then confirm.

   The connection stops working at once.

If you signed in to the same assistant more than once, each sign-in is listed on its own with the
time you signed in. Disconnect the ones you no longer use.

Changing your password, resetting it, recovering the account, changing its email address or
closing it also disconnects every assistant.

## Related

- [The public API and MCP servers](../../explanation/architecture/public-api-and-mcp.md)
- [ADR-0055: MCP servers behind flags](/adr/0055-mcp-servers-behind-flags)
