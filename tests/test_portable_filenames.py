"""Archive filename shortening must not turn a stored PDF into a script path."""

from __future__ import annotations

import io
import json
import zipfile

import pytest

from app.services.file_safety import classify_file, safe_file_name
from tests.file_safety_helpers import FILE_ID
from tests.recent_auth_cases import proof_headers
from tests.test_portable import DOC, _auth, _ctx
from tests.test_viewer_emit import shard_payload


@pytest.mark.parametrize(
    ("name", "suffix"),
    [
        pytest.param("a" * 111 + "launch.js.pdf", "pdf", id="review-vector"),
        pytest.param("a" * 150, "bin", id="no-extension"),
        pytest.param("a" * 150 + ".12345678901", "bin", id="eleven-character-extension"),
        pytest.param("a" * 116 + ".pdf", "pdf", id="exactly-at-limit"),
        pytest.param("a" * 150 + ".x", "bin", id="one-character-extension"),
        pytest.param("a" * 150 + ".1234567890", "bin", id="ten-character-extension"),
        pytest.param("a" * 150 + ".", "bin", id="empty-extension"),
        pytest.param(r"C:\folder/clinical? report.PDF", "bin", id="unsafe-path"),
        pytest.param("", "bin", id="empty-fallback"),
    ],
)
def test_opaque_filename_preserves_only_approved_suffix(name, suffix):
    safety = classify_file(name, "application/pdf", DOC)
    assert safe_file_name(FILE_ID, safety) == f"{FILE_ID}.{suffix}"


@pytest.mark.asyncio
async def test_long_pdf_archive_path_round_trips_and_reaches_viewer(client):
    filename = "a" * 111 + "launch.js.pdf"
    token, unit_id, self_id = await _ctx(client, "filename-src@example.com")
    headers = _auth(token)
    uploaded = await client.post(
        f"/families/{unit_id}/documents",
        data={"member_id": self_id, "document_type": "lab_report"},
        files={"file": (filename, DOC, "application/pdf")},
        headers=headers,
    )
    assert uploaded.status_code == 201, uploaded.text
    assert len(uploaded.json()) == 1
    document = uploaded.json()[0]
    assert document["filename"] == filename

    response = await client.get(
        f"/families/{unit_id}/archive", headers=await proof_headers(client, headers, unit_id)
    )
    assert response.status_code == 200, response.text
    archive = response.content
    with zipfile.ZipFile(io.BytesIO(archive)) as z:
        rows = json.loads(z.read("data/documents.json"))
        assert len(rows) == 1
        row = rows[0]
        path = row["file_path"]
        assert path.endswith(".pdf")
        assert path == f"documents/{self_id}/{document['id']}.pdf"
        assert row["filename"] == filename
        assert z.read(path) == DOC
        viewer_rows = shard_payload(z.read("viewer/data/documents-000.js").decode(), "documents")[
            "rows"
        ]
        assert viewer_rows[0]["file_path"] == path
        assert viewer_rows[0]["filename"] == filename

    # The same document keeps its archive-relative path on another export.
    repeated = await client.get(
        f"/families/{unit_id}/archive", headers=await proof_headers(client, headers, unit_id)
    )
    assert repeated.status_code == 200, repeated.text
    with zipfile.ZipFile(io.BytesIO(repeated.content)) as z:
        assert json.loads(z.read("data/documents.json"))[0]["file_path"] == path

    token2, unit2, _ = await _ctx(client, "filename-dst@example.com")
    headers2 = _auth(token2)
    files = {"file": ("archive.zip", archive, "application/zip")}
    imported = await client.post(f"/families/{unit2}/archive/import", files=files, headers=headers2)
    assert imported.status_code == 200, imported.text
    assert imported.json()["counts"]["documents"] == 1
    documents = (await client.get(f"/families/{unit2}/documents", headers=headers2)).json()
    assert len(documents) == 1
    assert documents[0]["filename"] == filename
    assert documents[0]["content_type"] == "application/pdf"
    content = await client.get(
        f"/families/{unit2}/documents/{documents[0]['id']}/content", headers=headers2
    )
    assert content.status_code == 200
    assert content.content == DOC

    duplicate = await client.post(
        f"/families/{unit2}/archive/import", files=files, headers=headers2
    )
    assert duplicate.status_code == 409, duplicate.text
    assert duplicate.json()["detail"].startswith("archive_already_imported")
    assert len((await client.get(f"/families/{unit2}/documents", headers=headers2)).json()) == 1
