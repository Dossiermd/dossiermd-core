"""Build reviewed local password inputs into deterministic packaged hashes; never fetch."""

from __future__ import annotations

import argparse
import hashlib
import json
import tempfile
import unicodedata
from pathlib import Path

SOURCE_REVISION = "21537beae7465102a3ebbedea6a7852a0cbcb3c4"
SOURCE_PATH = "Passwords/Common-Credentials/100k-most-used-passwords-NCSC.txt"
NORMALIZATION = "NFKC then casefold; UTF-8; discard empty rows; deduplicate"
FORMAT = "sorted unique lowercase SHA-256 hex, one per LF-terminated line"
SCREENING_VARIANTS = ["NFKC then casefold", "NFKC then casefold then strip surrounding whitespace"]


def build_corpus(
    input_path: Path,
    license_path: Path,
    *,
    expect_sha256: str,
    expect_license_sha256: str,
    output_dir: Path,
) -> dict[str, object]:
    source, license_bytes = input_path.read_bytes(), license_path.read_bytes()
    if hashlib.sha256(source).hexdigest() != expect_sha256:
        raise ValueError("password corpus input checksum mismatch")
    if hashlib.sha256(license_bytes).hexdigest() != expect_license_sha256:
        raise ValueError("password corpus license checksum mismatch")
    rows = source.decode("utf-8").splitlines()
    normalized = (unicodedata.normalize("NFKC", row).casefold() for row in rows)
    hashes = sorted({hashlib.sha256(row.encode("utf-8")).hexdigest() for row in normalized if row})
    asset = "".join(row + "\n" for row in hashes).encode("ascii")
    base_url = f"https://raw.githubusercontent.com/danielmiessler/SecLists/{SOURCE_REVISION}"
    manifest: dict[str, object] = {
        "schema_version": 1,
        "password_policy_version": 1,
        "source_repository": "https://github.com/danielmiessler/SecLists",
        "source_revision": SOURCE_REVISION,
        "source_path": SOURCE_PATH,
        "source_url": f"{base_url}/{SOURCE_PATH}",
        "input_sha256": expect_sha256,
        "input_bytes": len(source),
        "input_lines": len(rows),
        "normalization": NORMALIZATION,
        "screening_variants": SCREENING_VARIANTS,
        "format": FORMAT,
        "entry_count": len(hashes),
        "output_bytes": len(asset),
        "output_sha256": hashlib.sha256(asset).hexdigest(),
        "license": "MIT",
        "license_copyright": "Copyright (c) 2018 Daniel Miessler",
        "license_url": f"{base_url}/LICENSE",
        "license_sha256": expect_license_sha256,
        "origin_attribution": (
            "UK NCSC published top-100k passwords derived from Have I Been Pwned Pwned Passwords"
        ),
        "origin_license": (
            "NCSC list: Crown copyright, Open Government Licence v3.0. "
            "Have I Been Pwned Pwned Passwords: no licensing or attribution requirement"
        ),
        "origin_license_url": (
            "https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/"
        ),
    }
    outputs = {
        "common_passwords.sha256": asset,
        "common_passwords.LICENSE": license_bytes,
        "common_passwords.manifest.json": (
            json.dumps(manifest, sort_keys=True, indent=2) + "\n"
        ).encode(),
    }
    output_dir.mkdir(parents=True, exist_ok=True)
    # Generate all bytes before staging, then replace from the same filesystem.
    with tempfile.TemporaryDirectory(dir=output_dir.parent) as staging:
        for name, content in outputs.items():
            (Path(staging) / name).write_bytes(content)
        for name in outputs:
            (Path(staging) / name).replace(output_dir / name)
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--license", required=True, type=Path)
    parser.add_argument("--expect-sha256", required=True)
    parser.add_argument("--expect-license-sha256", required=True)
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args()
    build_corpus(
        args.input,
        args.license,
        expect_sha256=args.expect_sha256,
        expect_license_sha256=args.expect_license_sha256,
        output_dir=args.output_dir,
    )


if __name__ == "__main__":
    main()
