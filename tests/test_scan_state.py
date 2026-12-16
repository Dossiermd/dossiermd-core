from app.config import Settings
from app.models.document import ScanStatus
from app.services.scan_state import initial_scan_status


def test_no_scanner_means_not_scanned():
    assert initial_scan_status(Settings(clamav_host="")) is ScanStatus.not_scanned


def test_configured_scanner_means_pending():
    assert initial_scan_status(Settings(clamav_host="clamav")) is ScanStatus.pending


async def test_document_out_carries_scan_status(client):
    # Upload with no scanner configured (conftest default) -> not_scanned, as today.
    from tests.test_malware_scan import CLEAN, _ctx, _upload

    token, unit, self_id = await _ctx(client, "state@example.com")
    r = await _upload(client, token, unit, self_id, "a.pdf", CLEAN)
    assert r.status_code == 201
    body = r.json()
    doc = body[0] if isinstance(body, list) else body
    assert doc["scan_status"] == "not_scanned"


async def test_member_out_photo_scan_status_null_without_photo(client):
    from tests.test_malware_scan import _auth, _ctx

    token, unit, self_id = await _ctx(client, "nophoto@example.com")
    m = (await client.get(f"/families/{unit}/members/{self_id}", headers=_auth(token))).json()
    assert m["photo_scan_status"] is None
