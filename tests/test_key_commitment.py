"""Per-epoch key commitments.

A commitment lets the server tell a family's real keys from any other keys without holding them.
The vectors in ``tests/fixtures/key_commitments_v1.json`` are shared with the three clients.
"""

from __future__ import annotations

import json
import re
import uuid
from pathlib import Path

import pytest

from app.security.key_commitment import (
    COMMITMENT_LEN,
    commit_private,
    commit_standard,
    commitment_matches,
)

FIXTURE = Path(__file__).parent / "fixtures" / "key_commitments_v1.json"
SECURITY_DIR = Path(__file__).parent.parent / "app" / "security"


def _vectors() -> list[dict[str, object]]:
    data = json.loads(FIXTURE.read_text())
    assert data["version"] == 1
    vectors = data["vectors"]
    assert len(vectors) >= 3
    return vectors


@pytest.mark.parametrize("vector", _vectors(), ids=lambda v: f"epoch-{v['epoch']}")
def test_vectors_reproduce(vector: dict[str, object]) -> None:
    fid = uuid.UUID(str(vector["family_id"]))
    epoch = int(str(vector["epoch"]))
    dk_std = bytes.fromhex(str(vector["dk_standard"]))
    dk_priv = bytes.fromhex(str(vector["dk_private"]))
    assert commit_standard(dk_std, fid, epoch).hex() == vector["kc_std"]
    assert commit_private(dk_priv, fid, epoch).hex() == vector["kc_priv"]


def test_fixture_covers_the_epoch_range() -> None:
    epochs = {int(str(v["epoch"])) for v in _vectors()}
    assert {1, 2, 65535} <= epochs


def test_every_input_changes_the_commitment() -> None:
    fid = uuid.UUID("11111111-2222-3333-4444-555555555555")
    key = bytes(range(32))
    base = commit_standard(key, fid, 1)
    assert len(base) == COMMITMENT_LEN
    flipped = bytearray(key)
    flipped[0] ^= 1
    assert commit_standard(bytes(flipped), fid, 1) != base
    assert commit_standard(key, uuid.UUID(int=fid.int ^ 1), 1) != base
    assert commit_standard(key, fid, 2) != base
    # The two slots are domain-separated: the same key never commits alike.
    assert commit_private(key, fid, 1) != base


def test_matches_is_exact() -> None:
    fid = uuid.uuid4()
    key = bytes(32)
    kc = commit_standard(key, fid, 3)
    assert commitment_matches(kc, commit_standard(key, fid, 3))
    assert not commitment_matches(kc, commit_standard(key, fid, 4))
    assert not commitment_matches(kc, kc[:-1])
    assert not commitment_matches(b"", b"")


@pytest.mark.parametrize("epoch", [0, -1, 65536])
def test_epoch_outside_u16_is_refused(epoch: int) -> None:
    with pytest.raises(ValueError):
        commit_standard(bytes(32), uuid.uuid4(), epoch)


def test_short_key_is_refused() -> None:
    with pytest.raises(ValueError):
        commit_standard(bytes(31), uuid.uuid4(), 1)


def test_labels_are_not_prefixes_of_other_hkdf_labels() -> None:
    """A commitment key must never equal a key derived for another purpose."""
    labels: set[str] = set()
    for path in SECURITY_DIR.glob("*.py"):
        labels.update(re.findall(r'b"((?:dm-|dossiermd/)[a-z0-9./-]*\|)', path.read_text()))
    ours = {"dm-kc-v1|std", "dm-kc-v1|priv"}
    others = {label for label in labels if not label.startswith("dm-kc-v1|")}
    assert others, "found no other HKDF labels to compare against"
    for mine in ours:
        for other in others:
            assert not mine.startswith(other) and not other.startswith(mine), (mine, other)
