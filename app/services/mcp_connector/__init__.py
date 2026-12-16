"""The patient AI-assistant connector's credentials.

- ``tokens``: connector tokens (``dmc_``), OAuth access (``dma_``) and refresh (``dmr_``) tokens,
  the credential resolver the patient MCP endpoint calls, public URLs, and the PAT-rule sweep.
- ``clients``: OAuth client registration (RFC 7591) and client ID metadata documents.
- ``oauth``: the authorization server's flows (authorize, consent, code, refresh, revoke).

This package is patient realm. It never imports the operator MCP or the operator console.
"""
