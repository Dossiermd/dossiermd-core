"""`.github/scripts/saved_image_id.py`: the security shards' parser and restore image IDs are
the config digest a classic-store engine assigns on `docker load`, derived from the tarball and
never trusted from its file names (ubuntu-26.04's containerd-store runner daemon writes the
manifest-list digest to `--iidfile`, which named nothing in the dedicated engine)."""

from __future__ import annotations

import hashlib
import io
import json
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

SCRIPT = Path(".github/scripts/saved_image_id.py")
CONFIG = json.dumps({"architecture": "amd64", "os": "linux", "rootfs": {}}).encode()
DIGEST = hashlib.sha256(CONFIG).hexdigest()


def _tarball(path: Path, members: dict[str, bytes]) -> Path:
    with tarfile.open(path, "w") as tar:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return path


def _run(path: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 -- fixed interpreter and repository script
        [sys.executable, "-I", str(SCRIPT), str(path)], capture_output=True, text=True
    )


@pytest.mark.parametrize(
    "config_name",
    [f"blobs/sha256/{DIGEST}", f"{DIGEST}.json"],
    ids=["oci-layout-docker-25", "legacy-classic-save"],
)
def test_prints_the_config_digest(tmp_path, config_name):
    manifest = [{"Config": config_name, "RepoTags": None, "Layers": []}]
    members = {"manifest.json": json.dumps(manifest).encode(), config_name: CONFIG}
    if config_name.startswith("blobs/"):
        # The containerd store's index names the manifest list, not the config.
        members["index.json"] = json.dumps(
            {"manifests": [{"digest": "sha256:" + "1" * 64}]}
        ).encode()
    result = _run(_tarball(tmp_path / "image.tar", members))
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == f"sha256:{DIGEST}"


def _refusal(tmp_path, members: dict[str, bytes]) -> str:
    result = _run(_tarball(tmp_path / "image.tar", members))
    assert result.returncode != 0 and result.stdout == ""
    return result.stderr


def test_refuses_a_config_blob_that_does_not_hash_to_its_name(tmp_path):
    name = f"blobs/sha256/{DIGEST}"
    manifest = json.dumps([{"Config": name}]).encode()
    err = _refusal(tmp_path, {"manifest.json": manifest, name: CONFIG + b" "})
    assert "does not hash to its name" in err


def test_refuses_more_than_one_image(tmp_path):
    name = f"blobs/sha256/{DIGEST}"
    manifest = json.dumps([{"Config": name}, {"Config": name}]).encode()
    err = _refusal(tmp_path, {"manifest.json": manifest, name: CONFIG})
    assert "exactly one image" in err


@pytest.mark.parametrize(
    "members",
    [
        {},
        {"manifest.json": json.dumps([{"Config": "blobs/sha256/" + DIGEST}]).encode()},
        {"manifest.json": json.dumps([{"Config": "blobs/sha256/not-a-digest"}]).encode()},
        {"manifest.json": json.dumps([{"RepoTags": None}]).encode()},
    ],
    ids=["no-manifest", "missing-config-blob", "malformed-digest", "no-config-key"],
)
def test_refuses_an_incomplete_tarball(tmp_path, members):
    assert _refusal(tmp_path, members)
