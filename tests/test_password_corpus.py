"""Pinned, integrity-checked password data must survive wheel packaging."""

import hashlib
import json
import subprocess
import sys
import zipfile
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from app.security.password_policy import load_password_corpus

DATA = Path("app/security/data")


def generate(tmp_path):
    source = tmp_path / "input.txt"
    source.write_bytes("Harbor lantern\nＨＡＲＢＯＲ ＬＡＮＴＥＲＮ\n\nVelvet quilts\n".encode())
    license_file = tmp_path / "LICENSE"
    license_file.write_bytes(b"Synthetic test license\n")
    out = tmp_path / "out"
    command = [
        sys.executable,
        "scripts/build_password_corpus.py",
        "--input",
        str(source),
        "--license",
        str(license_file),
        "--expect-sha256",
        hashlib.sha256(source.read_bytes()).hexdigest(),
        "--expect-license-sha256",
        hashlib.sha256(license_file.read_bytes()).hexdigest(),
        "--output-dir",
        str(out),
    ]
    subprocess.run(command, check=True)  # noqa: S603 — fixed local generator and synthetic inputs
    return source, license_file, out, command


def test_generator_is_deterministic_and_verifies_before_writing(tmp_path):
    source, license_file, out, command = generate(tmp_path)
    manifest = json.loads((out / "common_passwords.manifest.json").read_text())
    assert manifest["entry_count"] == 2
    first = {p.name: p.read_bytes() for p in out.iterdir()}
    subprocess.run(command, check=True)  # noqa: S603 — fixed local generator and synthetic inputs
    assert first == {p.name: p.read_bytes() for p in out.iterdir()}
    assert len(load_password_corpus(out)) == 2
    license_file.write_bytes(b"changed license\n")
    assert subprocess.run(command, capture_output=True).returncode != 0  # noqa: S603 — fixed local generator and synthetic inputs
    assert first == {p.name: p.read_bytes() for p in out.iterdir()}
    source.write_bytes(b"changed input\n")
    assert subprocess.run(command, capture_output=True).returncode != 0  # noqa: S603 — fixed local generator and synthetic inputs
    assert first == {p.name: p.read_bytes() for p in out.iterdir()}


def test_committed_asset_manifest_and_license_agree():
    manifest = json.loads((DATA / "common_passwords.manifest.json").read_text())
    assert manifest["input_lines"] == 99840
    assert manifest["entry_count"] == len(load_password_corpus(DATA)) == 97746
    assert hashlib.sha256((DATA / "common_passwords.sha256").read_bytes()).hexdigest() == (
        "8cd12feb4df894b7ead118e7a02c7ba55a234df38a540c4067e1f509f735b8cb"
    )
    assert hashlib.sha256((DATA / "common_passwords.LICENSE").read_bytes()).hexdigest() == (
        "3dbdc93d5f8829de0941744841730a09c106d0732e5ae0e98ca1d77be7ded66c"
    )


def test_generated_and_committed_manifests_state_the_confirmed_origin_terms(tmp_path):
    _, _, out, _ = generate(tmp_path)
    generated = json.loads((out / "common_passwords.manifest.json").read_text())
    committed = json.loads((DATA / "common_passwords.manifest.json").read_text())
    for manifest in (generated, committed):
        assert "origin_terms_release_gate" not in manifest
        assert "Open Government Licence v3.0" in manifest["origin_license"]
        assert manifest["origin_license_url"].endswith("/open-government-licence/version/3/")


@pytest.mark.parametrize(
    "corruption",
    [
        "missing_asset",
        "missing_manifest",
        "missing_license",
        "count",
        "output_hash",
        "license_hash",
        "invalid_hex",
        "uppercase",
        "duplicate",
        "unsorted",
        "unterminated",
        "schema",
        "policy_version",
    ],
)
def test_corruption_refuses_loading(tmp_path, corruption):
    _, _, out, _ = generate(tmp_path)
    asset = out / "common_passwords.sha256"
    manifest_path = out / "common_passwords.manifest.json"
    manifest = json.loads(manifest_path.read_text())
    if corruption.startswith("missing_"):
        {
            "missing_asset": asset,
            "missing_manifest": manifest_path,
            "missing_license": out / "common_passwords.LICENSE",
        }[corruption].unlink()
    elif corruption in {"invalid_hex", "uppercase", "duplicate", "unsorted", "unterminated"}:
        rows = asset.read_bytes().splitlines(keepends=True)
        content = {
            "invalid_hex": b"z" * 64 + b"\n" + rows[1],
            "uppercase": rows[0].upper() + rows[1],
            "duplicate": rows[0] * 2,
            "unsorted": b"".join(reversed(rows)),
            "unterminated": asset.read_bytes().rstrip(b"\n"),
        }[corruption]
        asset.write_bytes(content)
        manifest["output_sha256"] = hashlib.sha256(content).hexdigest()
        manifest["output_bytes"] = len(content)
    else:
        key = {
            "count": "entry_count",
            "output_hash": "output_sha256",
            "license_hash": "license_sha256",
            "schema": "schema_version",
            "policy_version": "password_policy_version",
        }[corruption]
        manifest[key] = 999
    if manifest_path.exists():
        manifest_path.write_text(json.dumps(manifest))
    with pytest.raises(RuntimeError):
        load_password_corpus(out)


async def test_lifespan_rejects_asset_before_migrations(monkeypatch):
    import app.main as main

    # The env operator bootstrap is gone; migrations are the first refused work.
    migrations = AsyncMock()
    monkeypatch.setattr(main, "_apply_migrations", migrations)

    def broken():
        raise RuntimeError("password corpus unavailable")

    monkeypatch.setattr(main, "common_password_hashes", broken)
    with pytest.raises(RuntimeError, match="password corpus unavailable"):
        async with main.lifespan(main.app):
            pytest.fail("startup must refuse")
    migrations.assert_not_awaited()


def test_wheel_contains_exact_corpus_license_and_manifest(tmp_path):
    from hatchling.build import build_wheel

    wheel = build_wheel(str(tmp_path))
    with zipfile.ZipFile(tmp_path / wheel) as archive:
        for path in DATA.glob("common_passwords.*"):
            assert archive.read(path.as_posix()) == path.read_bytes()
        assert len([p for p in archive.namelist() if p.startswith(DATA.as_posix() + "/")]) == 3
