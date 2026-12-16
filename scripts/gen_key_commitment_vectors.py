"""Write ``tests/fixtures/key_commitments_v1.json``: the shared key-commitment vectors.

The server (``tests/test_key_commitment.py``) and the web, Android and iOS twins read the file.
Inputs are fixed, so re-running the script reproduces it byte for byte.

    python scripts/gen_key_commitment_vectors.py
"""

from __future__ import annotations

import hashlib
import json
import uuid
from pathlib import Path

from app.security.key_commitment import commit_private, commit_standard

OUT = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "key_commitments_v1.json"

_CASES = (
    ("6f1c2a3e-8b4d-4c5e-9f60-7a8b9c0d1e2f", 1),
    ("6f1c2a3e-8b4d-4c5e-9f60-7a8b9c0d1e2f", 2),
    ("00000000-0000-4000-8000-000000000001", 65535),
)


def _key(tag: str) -> bytes:
    return hashlib.sha256(tag.encode("ascii")).digest()


def main() -> None:
    vectors = []
    for fid_text, epoch in _CASES:
        fid = uuid.UUID(fid_text)
        dk_std = _key(f"dk_standard|{fid_text}|{epoch}")
        dk_priv = _key(f"dk_private|{fid_text}|{epoch}")
        vectors.append(
            {
                "family_id": fid_text,
                "epoch": epoch,
                "dk_standard": dk_std.hex(),
                "dk_private": dk_priv.hex(),
                "kc_std": commit_standard(dk_std, fid, epoch).hex(),
                "kc_priv": commit_private(dk_priv, fid, epoch).hex(),
            }
        )
    doc = {
        "version": 1,
        "construction": (
            "kc = HMAC-SHA256(HKDF-SHA256(key, salt=none, info=label, L=32), "
            "family_id 16 bytes || epoch u16 big-endian); label dm-kc-v1|std or dm-kc-v1|priv"
        ),
        "vectors": vectors,
    }
    OUT.write_text(json.dumps(doc, indent=2) + "\n")


if __name__ == "__main__":
    main()
