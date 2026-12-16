"""The public developer API's scope registry.

One place both the mint UI (control plane) and ``require_scope`` (data plane)
read, so a new resource always ships with a scope guarding it — mirrors
``app/services/feature_flags.py`` KNOWN_FLAGS as a registry-of-truth pattern.
"""

from __future__ import annotations

# (scope, description) — domain-level, deliberately coarse for v1. Grows as more
# resources are curated onto /api/v1.
API_SCOPES: list[tuple[str, str]] = [
    ("profile:read", "Your profile + the family roster (names, not health data)"),
    ("measurements:read", "Read vitals / time-series readings"),
    ("measurements:write", "Log or bulk-push readings"),
    ("records:read", "Read medical records (conditions, procedures, notes)"),
    ("documents:read", "List document metadata and download files"),
    ("documents:write", "Upload documents"),
    ("labs:read", "Read lab panels and results"),
    ("supplements:read", "Read your supplement/medication regimen"),
    ("supplements:write", "Log a supplement/medication dose"),
    ("events:read", "Read calendar events and reminders"),
    ("events:write", "Create calendar events and reminders"),
]

_ALL_SCOPES = {key for key, _ in API_SCOPES}
_READ_SCOPES = {key for key in _ALL_SCOPES if key.endswith(":read")}
_WRITE_SCOPES = {key for key in _ALL_SCOPES if key.endswith(":write")}

# Convenience umbrellas offered in the mint UI, resolved to their constituent scopes.
# "write" implies "read" (you can't sensibly write something you can't read back).
UMBRELLA_READ = "read"
UMBRELLA_WRITE = "write"


def expand_scopes(requested: list[str]) -> set[str]:
    """Resolve umbrella tokens ("read"/"write") + literal scope strings into the
    concrete scope set a token is granted. Unknown strings are dropped silently —
    a stale/typo'd scope in a request just grants nothing, never an error that
    leaks which scopes exist."""
    out: set[str] = set()
    for s in requested:
        if s == UMBRELLA_READ:
            out |= _READ_SCOPES
        elif s == UMBRELLA_WRITE:
            out |= _READ_SCOPES | _WRITE_SCOPES
        elif s in _ALL_SCOPES:
            out.add(s)
    return out


def downscope_to_read(scopes: set[str]) -> set[str]:
    """Drop every write scope — used for the read-only toggle and for a viewer-role
    owner (who can never hold a write scope) at both mint time and call time."""
    return {s for s in scopes if s in _READ_SCOPES}
