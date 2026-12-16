"""The owner browser corpus is reproducible and contains executable positive controls."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_corpus_metadata_and_zip_timestamps_are_fixed(tmp_path):
    outputs = []
    for stamp, zone in [("0", "Pacific/Honolulu"), ("2000000000", "Europe/London")]:
        target = tmp_path / stamp
        subprocess.run(  # noqa: S603 — fixed repository script and temporary test output.
            [sys.executable, str(ROOT / "web/e2e/file_safety_corpus.py"), str(target)],
            check=True,
            env={**os.environ, "SOURCE_DATE_EPOCH": stamp, "TZ": zone},
        )
        outputs.append(
            {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in target.iterdir()}
        )
        manifest = json.loads((target / "manifest.json").read_text())
        assert manifest["created_at"] == "2026-10-16T12:00:00Z"
        assert manifest["photo_b_version"] == "2026-10-16T12:00:01Z"
        assert manifest["file_policy_version"] == 1
        for archive in target.glob("*.zip"):
            with zipfile.ZipFile(archive) as z:
                assert all(i.date_time == (2026, 10, 16, 12, 0, 0) for i in z.infolist())
        pdf = (target / "actions.pdf").read_bytes()
        for marker in [b"/OpenAction", b"/AA", b"/EmbeddedFiles", b"text#2Fhtml", b"startxref"]:
            assert marker in pdf
        for name in ["active.html", "active.svg"]:
            payload = (target / name).read_text()
            for marker in [
                "FS_EXEC",
                "postMessage",
                "window.open",
                "location",
                "__fs_execution_probe",
            ]:
                assert marker in payload
    assert outputs[0] == outputs[1]


def test_viewer_fixture_assembly_is_independent_of_ambient_clock(tmp_path):
    if shutil.which("node") is None:
        if os.environ.get("DM_TEST_REQUIRE_NODE") == "1":
            pytest.fail("DM_TEST_REQUIRE_NODE=1 requires Node")
        pytest.skip("Node is required to run the viewer fixture builder")
    script = """
import {readFixtures,buildDatasets,buildBoot,writeViewerData,copyArchiveFiles} from './viewer/scripts/fixture-archive.mjs';
const {rowsByKey,manifest,previews}=readFixtures();
const datasets=buildDatasets(rowsByKey);
const {boot}=buildBoot({rowsByKey,manifest,previews,datasets});
if(boot.manifest.created_at!=='2026-07-21T09:15:00+00:00') throw Error('fixture clock drift');
writeViewerData(process.argv[1],{rowsByKey,datasets,boot});
copyArchiveFiles(process.argv[1],{rowsByKey,previews});
"""
    snapshots = []
    for stamp, zone in [("0", "Pacific/Honolulu"), ("2000000000", "Europe/London")]:
        target = tmp_path / stamp
        subprocess.run(  # noqa: S603 — fixed local Node fixture builder, no shell/network.
            ["node", "--input-type=module", "-e", script, str(target)],  # noqa: S607
            cwd=ROOT,
            env={**os.environ, "SOURCE_DATE_EPOCH": stamp, "TZ": zone},
            check=True,
        )
        snapshots.append(
            {str(p.relative_to(target)): p.read_bytes() for p in target.rglob("*") if p.is_file()}
        )
    assert snapshots[0] == snapshots[1]
