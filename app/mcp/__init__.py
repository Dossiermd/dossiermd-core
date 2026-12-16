"""Shared MCP core: a stateless Streamable-HTTP subset used by both MCP realms.

Realm guard (enforced by ``tests/test_mcp_realm_guard.py``): this package imports nothing
from the admin API, ``app.services.secops``, ``app.api.v1`` or either realm package.
"""
