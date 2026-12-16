# DossierMD MCP bridge

A bridge for people who connect an AI assistant to DossierMD over the Model Context Protocol
(MCP). The full guide is [Public API and MCP](../../devdocs/docs/explanation/architecture/public-api-and-mcp.md).

| Path | What it is |
|---|---|
| `dossiermd_mcp_bridge.py` | A small stdio-to-HTTP relay for MCP clients that can only start local programs (Claude Desktop) |
| `tests/test_bridge.py` | The bridge's tests, against a local HTTP server |

## The bridge

Claude Code and the hosted assistants (claude.ai, ChatGPT) talk to DossierMD's MCP endpoint
over HTTP directly, so they don't need it. Claude Desktop's config file starts local programs
that speak MCP on stdin and stdout; the bridge is that program.

- It reads one JSON-RPC message per line on stdin, POSTs it to `DOSSIERMD_MCP_URL` with
  `Authorization: Bearer $DOSSIERMD_MCP_TOKEN`, and writes the answer as one line on stdout.
  A notification gets no answer.
- It holds no keys and opens no database. All checking happens on the server.
- It holds one token, so it talks to one server: the patient connector
  (`https://<app>/api/v1/mcp` with a `dmc_` token). Run two copies for two servers.
- It refuses to start without both variables, and refuses a URL that is not `https://`
  (plain `http://` is allowed only for `localhost` and loopback addresses).
- It never follows a redirect, because the token would go with it.
- Errors come back to the client as JSON-RPC errors for the request that failed; the bridge
  keeps running. A rejected token (HTTP 401), a rate limit (HTTP 429, with
  `retry_after_seconds`) and a network failure are also explained on stderr, which never
  contains the token.
- Each request times out after 120 seconds, and an answer larger than 8 MiB is refused.

Needs Python 3.9 or later, standard library only. Save the file somewhere stable and point the
config at it. The AI assistants page shows this config with your address and token filled in:

```json
{
  "mcpServers": {
    "dossiermd": {
      "command": "python3",
      "args": ["/path/to/dossiermd_mcp_bridge.py"],
      "env": {
        "DOSSIERMD_MCP_URL": "https://app.example.com/api/v1/mcp",
        "DOSSIERMD_MCP_TOKEN": "dmc_..."
      }
    }
  }
}
```

The token sits in that file in plain text. Keep the file private, and revoke the token on the AI
assistants page if the computer is lost.

Tests: `python -m pytest integrations/mcp/tests`.
