"""Vector (de)serialisation + similarity for the encrypted RAG store.

Embeddings are **encrypted at rest** (see ``app/models/embedding.py``): each chunk's
vector is packed to bytes, AES-256-GCM-encrypted under the family DEK (AAD-bound to the
chunk), and stored in ``embedding_ciphertext``. There is deliberately **no plaintext
pgvector column and no ANN index** — a plaintext vector sitting next to the ciphertext is
a lossy (for the hash stub, dictionary-exact) copy of the same Tier-1 text, recoverable
from a DB dump with no key. Instead retrieval decrypts the family's vectors inside the
crypto boundary and ranks them in memory. At family scale (thousands of chunks) an
exhaustive cosine scan is a few milliseconds and costs nothing a user can feel, while the
geometry never leaves the encryption boundary.

Vectors are packed as little-endian float32 — ample precision for cosine ranking and half
the size of float64.
"""

from __future__ import annotations

import struct

_FLOAT = "f"  # little-endian float32


def pack_vector(vec: list[float]) -> bytes:
    """Serialise an embedding to bytes (little-endian float32)."""
    return struct.pack(f"<{len(vec)}{_FLOAT}", *vec)


def unpack_vector(blob: bytes) -> list[float]:
    """Inverse of :func:`pack_vector`."""
    n = len(blob) // 4
    return list(struct.unpack(f"<{n}{_FLOAT}", blob))


def cosine_distance(a: list[float], b: list[float]) -> float:
    """Cosine distance ``1 - cos(a, b)`` — identical semantics to pgvector's
    ``cosine_distance`` (lower = more similar), so ranking is unchanged by the move from a
    SQL ANN scan to an in-memory scan. A zero-norm vector yields the max distance ``1.0``
    (never a division error)."""
    dot = 0.0
    na = 0.0
    nb = 0.0
    for x, y in zip(a, b, strict=True):
        dot += x * y
        na += x * x
        nb += y * y
    if na == 0.0 or nb == 0.0:
        return 1.0
    return 1.0 - dot / (na**0.5 * nb**0.5)


__all__ = ["pack_vector", "unpack_vector", "cosine_distance"]
