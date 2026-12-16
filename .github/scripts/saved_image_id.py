"""Print the image ID a classic-store Docker engine gives the one image in a `docker save` tarball.

The security shards build their parser and restore images on the runner's own daemon and load
the saved tarballs into a dedicated userns-remapped engine, which keeps the classic image store
(userns-remap does not run on the containerd store). There an image's ID is the SHA-256 of its
config blob. On a runner daemon that uses the containerd image store (GitHub's ubuntu-26.04
image, Docker 29), `docker build --iidfile` writes the manifest-list digest instead, so the built
ID never names anything in the dedicated engine and every parser case refused
`parser_unavailable`.

The tarball's `manifest.json` names the config blob. This reads it, checks the blob's bytes hash
to its name (the ID is derived, never trusted), and prints `sha256:<hex>`. Exactly one image per
tarball. Usage: saved_image_id.py <tarball>
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
import tarfile

_HEX = re.compile(r"[0-9a-f]{64}")


def config_id(path: str) -> str:
    with tarfile.open(path) as tar:
        entries = json.load(_member(tar, "manifest.json"))
        if not isinstance(entries, list) or len(entries) != 1:
            raise SystemExit("saved_image_id: the tarball must hold exactly one image")
        name = entries[0].get("Config") if isinstance(entries[0], dict) else None
        if not isinstance(name, str):
            raise SystemExit("saved_image_id: manifest.json names no config blob")
        # Docker 25+ writes `blobs/sha256/<hex>`; older classic-store saves wrote `<hex>.json`.
        digest = name.rsplit("/", 1)[-1].removesuffix(".json")
        if not _HEX.fullmatch(digest):
            raise SystemExit("saved_image_id: the config blob name is not a SHA-256 digest")
        if hashlib.sha256(_member(tar, name).read()).hexdigest() != digest:
            raise SystemExit("saved_image_id: the config blob does not hash to its name")
    return f"sha256:{digest}"


def _member(tar: tarfile.TarFile, name: str):  # noqa: ANN202 - an open binary member
    try:
        handle = tar.extractfile(name)
    except KeyError:
        handle = None
    if handle is None:
        raise SystemExit(f"saved_image_id: {name} is missing from the tarball")
    return handle


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: saved_image_id.py <tarball>")
    print(config_id(sys.argv[1]))
