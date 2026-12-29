"""Background malware scan of STORED files: the scan job's verdict
handling, tombstones, the sweep and the rescan entry point.

These tests change no upload path: pending rows are built by uploading with no
scanner configured (the row starts not_scanned) and then flipping the status in the DB. The
HTTP upload → pending → scan path is tested separately.
"""

import contextlib
import datetime as dt
import uuid

import pytest
import pytest_asyncio
from sqlalchemy import func, select

from app.models.audit import AuditAction, AuditLog
from app.models.document import Document, ParseStatus, ScanStatus
from app.models.embedding import DocumentChunk
from app.models.family import FamilyMember
from app.services import blob_mutation, file_scan
from app.services.blob_mutation import run_due_blob_deletes
from app.services.malware import MalwareFound, ScanInterrupted, ScannerUnavailable
from tests.device_transport import open_families_on_the_server
from tests.file_safety_helpers import CORPUS
from tests.test_malware_scan import CLEAN, EICAR, _auth, _ctx, _upload
from tests.window_counter import CountsInWindow


class ScriptedScanner:
    """verdict() follows a script: 'clean' | 'limit' | 'infected' | 'down' | 'interrupted'."""

    def __init__(self, *script):
        self.script = list(script)
        self.calls = 0

    async def scan(self, data, filename="file"):
        return None

    async def verdict(self, data, filename="file"):
        self.calls += 1
        step = self.script.pop(0) if self.script else "clean"
        if step == "down":
            raise ScannerUnavailable("connect refused")
        if step == "infected":
            raise MalwareFound(filename, "Eicar-Test-Signature")
        if step == "interrupted":
            raise ScanInterrupted("ConnectionResetError")
        return step


class RecordingDispatcher:
    def __init__(self):
        self.parsed: list[uuid.UUID] = []

    async def parse_document(self, session, document):
        self.parsed.append(document.id)


@pytest.fixture
def scanning_pending(client, monkeypatch):
    """The inline scan is a no-op so the test drives scan_stored_file itself. Uploads run with
    NO scanner configured (rows start not_scanned); `_pending_doc` then flips the row to
    pending in the DB. The HTTP path is tested separately.

    The upload's ticket is not carried to these runs (tests/test_tno_api_to_worker_handover.py
    does that), so the family's files open as the public demo's do."""
    open_families_on_the_server(monkeypatch.setattr)
    monkeypatch.setattr(file_scan, "INLINE_SCAN", False)
    return client


@pytest_asyncio.fixture
async def app_session(scanning_pending):
    """A session on the SAME database the `client` app writes to. The `client` fixture rebinds
    app.db.SessionLocal (tests/conftest.py); the conftest `db_session` is a SEPARATE in-memory
    engine, so rows uploaded through `client` don't exist there."""
    import app.db as _appdb

    async with _appdb.SessionLocal() as s:
        yield s


async def _set(model, row_id, **values):
    """Write columns on one row through a separate app session (committed)."""
    import app.db as _appdb

    async with _appdb.SessionLocal() as s:
        row = await s.get(model, row_id)
        for key, value in values.items():
            setattr(row, key, value)
        await s.commit()


async def _stored_doc(client, data=CLEAN):
    """Upload with no scanner: the row is stored not_scanned."""
    token, unit, self_id = await _ctx(client, f"{uuid.uuid4().hex[:8]}@example.com")
    r = await _upload(client, token, unit, self_id, "a.pdf", data)
    assert r.status_code == 201, r.text
    return token, unit, uuid.UUID(r.json()[0]["id"])


async def _pending_doc(client, data=CLEAN):
    """Upload with no scanner (the row is stored not_scanned), then mark it pending."""
    token, unit, doc_id = await _stored_doc(client, data)
    await _set(Document, doc_id, scan_status=ScanStatus.pending)
    return token, unit, doc_id


async def _pending_photo(client, data=b""):
    """Upload a profile photo with no scanner, then mark it pending."""
    token, unit, self_id = await _ctx(client, f"{uuid.uuid4().hex[:8]}@example.com")
    r = await client.put(
        f"/families/{unit}/members/{self_id}/photo",
        files={"file": ("avatar.png", (CORPUS / "control.png").read_bytes() + data, "image/png")},
        headers=_auth(token),
    )
    assert r.status_code == 200, r.text
    member_id = uuid.UUID(self_id)
    await _set(FamilyMember, member_id, photo_scan_status=ScanStatus.pending)
    return token, unit, member_id


@pytest.mark.parametrize("kind", ["document", "member_photo"])
@pytest.mark.parametrize("verdict", ["clean", "infected", "down", "interrupted"])
async def test_scan_prepares_without_transaction_and_discards_changed_revision(
    scanning_pending, app_session, kind, verdict
):
    setup = _pending_doc if kind == "document" else _pending_photo
    _, _, file_id = await setup(scanning_pending)
    model = Document if kind == "document" else FamilyMember
    dispatcher = RecordingDispatcher()

    class ReplacingScanner(ScriptedScanner):
        async def verdict(self, data, filename="file"):
            assert not app_session.in_transaction()
            if kind == "document":
                await _set(model, file_id, scan_status=ScanStatus.blocked, content_version=99)
            else:
                await _set(model, file_id, photo_scan_status=ScanStatus.blocked)
            return await super().verdict(data, filename)

    outcome = await file_scan.scan_stored_file(
        app_session, kind, file_id, scanner=ReplacingScanner(verdict), dispatcher=dispatcher
    )
    assert outcome == "gone"
    row = await app_session.get(model, file_id, populate_existing=True)
    status = row.scan_status if kind == "document" else row.photo_scan_status
    assert status is ScanStatus.blocked
    assert dispatcher.parsed == []


async def test_clean_verdict_marks_clean_and_parses(scanning_pending, app_session):
    _, _, doc_id = await _pending_doc(scanning_pending)
    await _set(Document, doc_id, parse_status=ParseStatus.pending)
    disp = RecordingDispatcher()
    out = await file_scan.scan_stored_file(
        app_session, "document", doc_id, scanner=ScriptedScanner("clean"), dispatcher=disp
    )
    assert out == "clean"
    doc = await app_session.get(Document, doc_id)
    assert doc.scan_status is ScanStatus.clean
    assert disp.parsed == [doc_id]


async def test_infected_verdict_tombstones(scanning_pending, app_session):
    token, unit, doc_id = await _pending_doc(scanning_pending, EICAR)
    out = await file_scan.scan_stored_file(
        app_session,
        "document",
        doc_id,
        scanner=ScriptedScanner("infected"),
        dispatcher=RecordingDispatcher(),
    )
    assert out == "blocked"
    doc = await app_session.get(Document, doc_id)
    assert doc.scan_status is ScanStatus.blocked
    content = (
        await app_session.execute(select(Document.content_ciphertext).where(Document.id == doc_id))
    ).scalar_one()
    assert doc.size_bytes == 0 and content == b"" and doc.storage_ref is None
    # The tombstone explains itself.
    shown = await scanning_pending.get(f"/families/{unit}/documents/{doc_id}", headers=_auth(token))
    assert shown.json()["filename"] == "a.pdf"
    notes = (
        await scanning_pending.get(f"/families/{unit}/notifications", headers=_auth(token))
    ).json()
    blocked = [n for n in notes if n["kind"] == "file_blocked"]
    assert len(blocked) == 1
    assert blocked[0]["document_id"] == str(doc_id)  # deep-links to the blocked document
    audit = (await scanning_pending.get(f"/families/{unit}/audit", headers=_auth(token))).json()
    hit = next(e for e in audit if e["action"] == "document_malware_blocked")
    assert hit["reason"] == "Action recorded."
    # The quota refunds: storage usage is summed from size_bytes.
    usage = (await scanning_pending.get(f"/families/{unit}/usage", headers=_auth(token))).json()
    assert usage["storage_used_bytes"] == 0


async def test_limit_verdict_is_always_blocked(scanning_pending, app_session, monkeypatch):
    from app.config import get_settings

    _, _, a = await _pending_doc(scanning_pending)
    assert (
        await file_scan.scan_stored_file(
            app_session,
            "document",
            a,
            scanner=ScriptedScanner("limit"),
            dispatcher=RecordingDispatcher(),
        )
        == "blocked"
    )
    assert (await app_session.get(Document, a)).scan_status is ScanStatus.blocked
    monkeypatch.setattr(get_settings(), "malware_scan_fail_closed", True)
    _, _, b = await _pending_doc(scanning_pending)
    assert (
        await file_scan.scan_stored_file(
            app_session,
            "document",
            b,
            scanner=ScriptedScanner("limit"),
            dispatcher=RecordingDispatcher(),
        )
        == "blocked"
    )
    doc = await app_session.get(Document, b)
    assert doc.scan_status is ScanStatus.blocked and doc.size_bytes == 0


async def test_outage_keeps_pending_across_many_attempts(scanning_pending, app_session):
    _, _, doc_id = await _pending_doc(scanning_pending)
    scanner = ScriptedScanner(*(["down"] * 25), "clean")
    for _ in range(25):
        assert (
            await file_scan.scan_stored_file(
                app_session, "document", doc_id, scanner=scanner, dispatcher=RecordingDispatcher()
            )
            == "unreachable"
        )
        assert (await app_session.get(Document, doc_id)).scan_status is ScanStatus.pending
    assert (
        await file_scan.scan_stored_file(
            app_session, "document", doc_id, scanner=scanner, dispatcher=RecordingDispatcher()
        )
        == "clean"
    )


async def test_outage_keeps_the_decrypt_audit(scanning_pending, app_session):
    """An unreachable attempt commits (releasing the row lock) rather than rolling back, so
    the key_unwrap the decrypt wrote survives — every plaintext access stays audited."""
    _, unit, doc_id = await _pending_doc(scanning_pending)

    async def unwraps() -> int:
        return (
            await app_session.execute(
                select(func.count())
                .select_from(AuditLog)
                .where(
                    AuditLog.family_id == uuid.UUID(unit),
                    AuditLog.action == AuditAction.key_unwrap,
                )
            )
        ).scalar_one()

    before = await unwraps()
    assert (
        await file_scan.scan_stored_file(
            app_session,
            "document",
            doc_id,
            scanner=ScriptedScanner("down"),
            dispatcher=RecordingDispatcher(),
        )
        == "unreachable"
    )
    assert await unwraps() > before
    assert (await app_session.get(Document, doc_id)).scan_status is ScanStatus.pending


class FakeRedis(CountsInWindow):
    """The few Redis calls the scan path makes: the interruption counter, publish, enqueue."""

    def __init__(self):
        self.store: dict[str, int] = {}
        self.ttl: dict[str, int] = {}

    async def incr(self, key):
        self.store[key] = self.store.get(key, 0) + 1
        return self.store[key]

    async def expire(self, key, seconds):
        self.ttl[key] = seconds

    async def delete(self, key):
        self.store.pop(key, None)
        self.ttl.pop(key, None)

    async def publish(self, *args):
        return 0

    async def enqueue_job(self, *args, **kwargs):
        return None


async def _run_job(redis, job_try, doc_id):
    """One ARQ try of the worker's scan job: "retry" when it asked to be retried."""
    from arq.worker import Retry

    from app.worker import main as worker

    try:
        return await worker.scan_file_job(
            {"redis": redis, "job_try": job_try}, "document", str(doc_id)
        )
    except Retry:
        return "retry"


def _counter_key(doc_id):
    return f"scan_interrupt:document:{doc_id}"


async def test_unreachable_tries_never_count_toward_the_interruption_limit(
    scanning_pending, monkeypatch
):
    """ARQ's job_try counts outage retries too. Under fail-closed, four unreachable tries
    then ONE dropped stream used to count as a limit and delete a clean file."""
    from app.config import get_settings
    from app.services import malware

    monkeypatch.setattr(get_settings(), "malware_scan_fail_closed", True)
    _, _, doc_id = await _pending_doc(scanning_pending)
    scanner = ScriptedScanner("down", "down", "down", "down", "interrupted")
    monkeypatch.setattr(malware, "get_scanner", lambda: scanner)
    redis = FakeRedis()
    for job_try in range(1, 6):
        assert await _run_job(redis, job_try, doc_id) == "retry"
    import app.db as _appdb

    async with _appdb.SessionLocal() as s:
        assert (await s.get(Document, doc_id)).scan_status is ScanStatus.pending
    assert redis.store == {_counter_key(doc_id): 1}
    assert redis.ttl == {_counter_key(doc_id): 24 * 3600}


@pytest.mark.parametrize(
    ("fail_closed", "expected"), [(False, ScanStatus.blocked), (True, ScanStatus.blocked)]
)
async def test_repeated_interruptions_count_as_a_limit(
    scanning_pending, monkeypatch, fail_closed, expected
):
    from app.config import get_settings
    from app.services import malware

    monkeypatch.setattr(get_settings(), "malware_scan_fail_closed", fail_closed)
    _, _, doc_id = await _pending_doc(scanning_pending)
    scanner = ScriptedScanner(*(["interrupted"] * file_scan.SCAN_INTERRUPT_MAX_TRIES))
    monkeypatch.setattr(malware, "get_scanner", lambda: scanner)
    redis = FakeRedis()
    for job_try in range(1, file_scan.SCAN_INTERRUPT_MAX_TRIES):
        assert await _run_job(redis, job_try, doc_id) == "retry"
    out = await _run_job(redis, file_scan.SCAN_INTERRUPT_MAX_TRIES, doc_id)
    assert out == expected.value
    import app.db as _appdb

    async with _appdb.SessionLocal() as s:
        assert (await s.get(Document, doc_id)).scan_status is expected
    assert redis.store == {}  # the verdict cleared the counter


async def test_a_verdict_clears_the_interruption_count(scanning_pending, monkeypatch):
    from app.services import malware

    _, _, doc_id = await _pending_doc(scanning_pending)
    limit = file_scan.SCAN_INTERRUPT_MAX_TRIES
    scanner = ScriptedScanner(*(["interrupted"] * (limit - 1)), "clean", "interrupted")
    monkeypatch.setattr(malware, "get_scanner", lambda: scanner)
    redis = FakeRedis()
    for job_try in range(1, limit):
        assert await _run_job(redis, job_try, doc_id) == "retry"
    assert redis.store == {_counter_key(doc_id): limit - 1}
    assert await _run_job(redis, limit, doc_id) == "clean"
    assert redis.store == {}
    # A rescan of the same file starts counting from zero: one drop is a retry, not a limit.
    await _set(Document, doc_id, scan_status=ScanStatus.pending)
    assert await _run_job(redis, 1, doc_id) == "retry"
    assert redis.store == {_counter_key(doc_id): 1}


@pytest.mark.parametrize("change", ["replace", "remove"])
async def test_a_new_photo_starts_with_no_interruptions(
    scanning_pending, app_session, monkeypatch, change
):
    """The count is kept per person, so a replaced or removed photo must take it along."""
    from app.deps import get_redis
    from app.main import app

    token, unit, member_id = await _pending_photo(scanning_pending)
    redis = FakeRedis()
    drops = file_scan.SCAN_INTERRUPT_MAX_TRIES - 1

    async def interrupted():
        return await file_scan.scan_stored_file(
            app_session,
            "member_photo",
            member_id,
            scanner=ScriptedScanner("interrupted"),
            dispatcher=RecordingDispatcher(),
            redis=redis,
        )

    for _ in range(drops):
        assert await interrupted() == "unreachable"
    key = f"scan_interrupt:member_photo:{member_id}"
    assert redis.store[key] == drops

    monkeypatch.setitem(app.dependency_overrides, get_redis, lambda: redis)
    path = f"/families/{unit}/members/{member_id}/photo"
    if change == "remove":
        r = await scanning_pending.delete(path, headers=_auth(token))
        assert r.status_code == 204, r.text
        assert key not in redis.store
        return
    photo = (CORPUS / "control.png").read_bytes()
    r = await scanning_pending.put(
        path, files={"file": ("avatar.png", photo, "image/png")}, headers=_auth(token)
    )
    assert r.status_code == 200, r.text
    assert key not in redis.store
    await _set(FamilyMember, member_id, photo_scan_status=ScanStatus.pending)
    assert await interrupted() == "unreachable"
    assert redis.store[key] == 1


async def test_the_inline_path_never_counts_an_interruption_as_a_limit(
    scanning_pending, app_session
):
    """No Redis (the inline scan inside an upload): an interruption leaves the row pending for
    the sweep, however often it happens."""
    _, _, doc_id = await _pending_doc(scanning_pending)
    for _ in range(file_scan.SCAN_INTERRUPT_MAX_TRIES + 1):
        assert (
            await file_scan.scan_stored_file(
                app_session,
                "document",
                doc_id,
                scanner=ScriptedScanner("interrupted"),
                dispatcher=RecordingDispatcher(),
            )
            == "unreachable"
        )
    assert (await app_session.get(Document, doc_id)).scan_status is ScanStatus.pending


async def test_with_no_scanner_a_swept_row_is_not_scanned_and_rescannable(
    scanning_pending, monkeypatch
):
    """The sweep runs whatever the configuration. With no DM_CLAMAV_HOST a pending row (a
    host removed after upload, or a restored backup) must end not_scanned, never `clean` for
    bytes nothing scanned, so `rescan` picks it up once a scanner is configured."""
    import app.db as _appdb
    from app.config import get_settings
    from app.services import malware

    monkeypatch.setattr(get_settings(), "clamav_host", "")
    monkeypatch.setattr(malware, "_scanner", None)
    _, unit, doc_id = await _pending_doc(scanning_pending)
    assert await _run_job(FakeRedis(), 1, doc_id) == "not_scanned"
    async with _appdb.SessionLocal() as s:
        assert (await s.get(Document, doc_id)).scan_status is ScanStatus.not_scanned
        assert await file_scan.queue_rescan(s, family_id=uuid.UUID(unit)) == 1
        await s.commit()
    async with _appdb.SessionLocal() as s:
        assert (await s.get(Document, doc_id)).scan_status is ScanStatus.pending


@pytest.mark.parametrize("kind", ["document", "member_photo"])
async def test_the_scan_locks_its_row_for_no_key_update(
    scanning_pending, app_session, monkeypatch, kind
):
    """The scan holds its row lock across a decrypt and the clamd round trip. A plain
    FOR UPDATE would block every FK insert referencing the row (they take FOR KEY SHARE)."""
    from sqlalchemy.dialects import postgresql

    if kind == "document":
        _, _, file_id = await _pending_doc(scanning_pending)
    else:
        _, _, file_id = await _pending_photo(scanning_pending)
    locks: list[str] = []
    real_execute = app_session.execute

    async def spy(statement, *args, **kwargs):
        if getattr(statement, "_for_update_arg", None) is not None:
            locks.append(str(statement.compile(dialect=postgresql.dialect())))
        return await real_execute(statement, *args, **kwargs)

    monkeypatch.setattr(app_session, "execute", spy)
    out = await file_scan.scan_stored_file(
        app_session,
        kind,
        file_id,
        scanner=ScriptedScanner("clean"),
        dispatcher=RecordingDispatcher(),
    )
    assert out == "clean"
    assert locks and all(q.endswith("FOR NO KEY UPDATE") for q in locks), locks


async def test_clean_private_document_is_not_parsed(scanning_pending, app_session):
    _, _, doc_id = await _pending_doc(scanning_pending)
    await _set(Document, doc_id, exclude_from_processing=True, parse_status=ParseStatus.pending)
    disp = RecordingDispatcher()
    out = await file_scan.scan_stored_file(
        app_session, "document", doc_id, scanner=ScriptedScanner("clean"), dispatcher=disp
    )
    assert out == "clean"
    assert (await app_session.get(Document, doc_id)).scan_status is ScanStatus.clean
    assert disp.parsed == []


async def test_already_decided_row_is_not_rescanned(scanning_pending, app_session):
    _, _, doc_id = await _pending_doc(scanning_pending)
    s = ScriptedScanner("clean", "infected")
    await file_scan.scan_stored_file(
        app_session, "document", doc_id, scanner=s, dispatcher=RecordingDispatcher()
    )
    assert (
        await file_scan.scan_stored_file(
            app_session, "document", doc_id, scanner=s, dispatcher=RecordingDispatcher()
        )
        == "gone"
    )
    assert s.calls == 1


async def test_unknown_file_is_gone(scanning_pending, app_session):
    s = ScriptedScanner("infected")
    for kind in ("document", "member_photo"):
        assert (
            await file_scan.scan_stored_file(
                app_session, kind, uuid.uuid4(), scanner=s, dispatcher=RecordingDispatcher()
            )
            == "gone"
        )
    assert s.calls == 0


async def test_sweep_enqueues_only_stale_pending(scanning_pending, app_session):
    class Pool:
        def __init__(self):
            self.jobs = []

        async def enqueue_job(self, name, *args, _job_id=None, **_):
            self.jobs.append((name, args, _job_id))

    _, _, doc_id = await _pending_doc(scanning_pending)
    await _stored_doc(scanning_pending)  # a not_scanned row is never swept
    pool = Pool()

    assert (
        await file_scan.enqueue_due_scans(app_session, pool, older_than=dt.timedelta(hours=1)) == 0
    )
    assert (
        await file_scan.enqueue_due_scans(app_session, pool, older_than=dt.timedelta(seconds=0))
        == 1
    )
    assert pool.jobs == [("scan_file_job", ("document", str(doc_id)), f"scan:document:{doc_id}")]


async def test_sweep_alarms_on_rows_pending_too_long_without_ids(
    scanning_pending, app_session, monkeypatch, caplog
):
    from app.config import get_settings

    class Pool:
        async def enqueue_job(self, *args, **kwargs):
            return None

    _, _, doc_id = await _pending_doc(scanning_pending)
    monkeypatch.setattr(get_settings(), "scan_stuck_alarm_seconds", 0)
    monkeypatch.setattr(file_scan, "_last_alarm", {})
    caplog.set_level("ERROR", logger="mm.file_scan")
    await file_scan.enqueue_due_scans(app_session, Pool(), older_than=dt.timedelta(seconds=0))
    alarms = [r for r in caplog.records if r.getMessage() == "scan pending too long"]
    assert [(r.kind, r.count) for r in alarms] == [("document", 1)]
    assert str(doc_id) not in caplog.text and "a.pdf" not in caplog.text
    # Throttled: a second sweep inside the hour stays quiet.
    caplog.clear()
    await file_scan.enqueue_due_scans(app_session, Pool(), older_than=dt.timedelta(seconds=0))
    assert not [r for r in caplog.records if r.getMessage() == "scan pending too long"]


# --- member photos ------------------------------------------------------------


async def test_infected_member_photo_is_removed(scanning_pending, app_session):
    token, unit, member_id = await _pending_photo(scanning_pending, EICAR)
    out = await file_scan.scan_stored_file(
        app_session,
        "member_photo",
        member_id,
        scanner=ScriptedScanner("infected"),
        dispatcher=RecordingDispatcher(),
    )
    assert out == "blocked"
    member = (
        await scanning_pending.get(f"/families/{unit}/members/{member_id}", headers=_auth(token))
    ).json()
    assert member["has_photo"] is False
    assert member["photo_scan_status"] == "blocked"
    row = await app_session.get(FamilyMember, member_id)
    assert row.photo_storage_ref is None and row.photo_size_bytes == 0
    assert row.photo_content_type is None
    notes = (
        await scanning_pending.get(f"/families/{unit}/notifications", headers=_auth(token))
    ).json()
    photo_notes = [
        n for n in notes if n["kind"] == "file_blocked" and n["member_id"] == str(member_id)
    ]
    assert photo_notes and all(n["document_id"] is None for n in photo_notes)
    audit = (await scanning_pending.get(f"/families/{unit}/audit", headers=_auth(token))).json()
    assert any(e["action"] == "member_photo_malware_blocked" for e in audit)


async def test_clean_member_photo_is_marked_clean(scanning_pending, app_session):
    token, unit, member_id = await _pending_photo(scanning_pending)
    disp = RecordingDispatcher()
    out = await file_scan.scan_stored_file(
        app_session,
        "member_photo",
        member_id,
        scanner=ScriptedScanner("clean"),
        dispatcher=disp,
    )
    assert out == "clean"
    member = (
        await scanning_pending.get(f"/families/{unit}/members/{member_id}", headers=_auth(token))
    ).json()
    assert member["has_photo"] is True and member["photo_scan_status"] == "clean"
    assert disp.parsed == []


# --- rescan (legacy not_scanned rows) -----------------------------------------


async def test_blocked_rescanned_document_leaves_search(scanning_pending, app_session):
    _, unit, doc_id = await _stored_doc(scanning_pending, EICAR)
    await _set(Document, doc_id, text_ciphertext=b"stored text", parse_status=ParseStatus.parsed)
    import app.db as _appdb

    async with _appdb.SessionLocal() as s:
        s.add(
            DocumentChunk(
                family_id=uuid.UUID(unit),
                document_id=doc_id,
                chunk_index=0,
                embedding_ciphertext=b"e",
                chunk_ciphertext=b"c",
            )
        )
        await s.commit()

    assert await file_scan.queue_rescan(app_session, family_id=uuid.UUID(unit)) == 1
    await app_session.commit()
    out = await file_scan.scan_stored_file(
        app_session,
        "document",
        doc_id,
        scanner=ScriptedScanner("infected"),
        dispatcher=RecordingDispatcher(),
    )
    assert out == "blocked"
    doc = await app_session.get(Document, doc_id)
    text = (
        await app_session.execute(select(Document.text_ciphertext).where(Document.id == doc_id))
    ).scalar_one()
    assert doc.scan_status is ScanStatus.blocked and text is None
    chunks = (
        await app_session.execute(
            select(func.count())
            .select_from(DocumentChunk)
            .where(DocumentChunk.document_id == doc_id)
        )
    ).scalar_one()
    assert chunks == 0


async def test_rescan_clean_does_not_reparse(scanning_pending, app_session):
    _, unit, doc_id = await _stored_doc(scanning_pending)
    await _set(Document, doc_id, parse_status=ParseStatus.parsed)
    assert await file_scan.queue_rescan(app_session, family_id=uuid.UUID(unit)) == 1
    await app_session.commit()
    disp = RecordingDispatcher()
    out = await file_scan.scan_stored_file(
        app_session, "document", doc_id, scanner=ScriptedScanner("clean"), dispatcher=disp
    )
    assert out == "clean"
    assert (await app_session.get(Document, doc_id)).scan_status is ScanStatus.clean
    assert disp.parsed == []


async def test_rescan_scope_and_statuses(scanning_pending, app_session):
    _, unit_a, legacy_a = await _stored_doc(scanning_pending)
    _, _, legacy_b = await _stored_doc(scanning_pending)
    _, _, already = await _pending_doc(scanning_pending)
    _, _, photo_member = await _pending_photo(scanning_pending)
    await _set(FamilyMember, photo_member, photo_scan_status=ScanStatus.not_scanned)

    # One family: only its not_scanned rows.
    assert await file_scan.queue_rescan(app_session, family_id=uuid.UUID(unit_a)) == 1
    await app_session.commit()  # Each bounded batch owns its ordered family leases.
    # Everywhere: the other legacy document and the legacy photo (the pending row is untouched).
    assert await file_scan.queue_rescan(app_session, family_id=None) == 2
    await app_session.commit()
    for doc_id in (legacy_a, legacy_b, already):
        assert (await app_session.get(Document, doc_id)).scan_status is ScanStatus.pending
    member = await app_session.get(FamilyMember, photo_member)
    assert member.photo_scan_status is ScanStatus.pending


async def test_cli_rescan_prints_the_count(scanning_pending, monkeypatch, capsys):
    import json

    import app.db as _appdb
    from app import cli

    _, unit, doc_id = await _stored_doc(scanning_pending)
    monkeypatch.setattr(cli, "SessionLocal", _appdb.SessionLocal)
    await cli._rescan(cli.build_parser().parse_args(["rescan", "--family", unit]))
    assert json.loads(capsys.readouterr().out) == {"family": unit, "queued": 1}
    async with _appdb.SessionLocal() as s:
        assert (await s.get(Document, doc_id)).scan_status is ScanStatus.pending


async def test_cli_rescan_reports_incomplete_when_family_is_busy(
    scanning_pending, monkeypatch, capsys
):
    import json

    import app.db as _appdb
    from app import cli

    _, unit, doc_id = await _stored_doc(scanning_pending)
    monkeypatch.setattr(cli, "SessionLocal", _appdb.SessionLocal)

    async def busy(*args, **kwargs):
        return False

    with monkeypatch.context() as held:
        held.setattr(file_scan, "acquire_family_crypto_lock", busy)
        with pytest.raises(SystemExit) as refusal:
            await cli._rescan(cli.build_parser().parse_args(["rescan", "--family", unit]))
        assert refusal.value.code == 2
    assert json.loads(capsys.readouterr().out) == {"family": unit, "queued": 0, "complete": False}
    await cli._rescan(cli.build_parser().parse_args(["rescan", "--family", unit]))
    assert json.loads(capsys.readouterr().out) == {"family": unit, "queued": 1}
    async with _appdb.SessionLocal() as session:
        assert (await session.get(Document, doc_id)).scan_status is ScanStatus.pending


def test_cli_rescan_needs_exactly_one_scope():
    from app import cli

    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["rescan"])
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["rescan", "--all", "--family", str(uuid.uuid4())])
    assert cli.build_parser().parse_args(["rescan", "--all"]).all is True


# --- commit before blob delete --------------------------------------------------


class _RecordingStore:
    backend = "fs"

    def __init__(self, blobs):
        self.blobs = dict(blobs)
        self.deleted: list[str] = []

    async def get(self, ref):
        return self.blobs[ref]

    async def delete(self, ref):
        self.deleted.append(ref)


async def _external_pending_doc(client, monkeypatch, data=EICAR):
    """A pending document whose ciphertext lives in a (fake) external blob store."""
    import app.db as _appdb
    from app.services import documents as documents_service
    from app.services.inbound_mail import storage as inbound_storage

    _, _, doc_id = await _pending_doc(client, data)
    async with _appdb.SessionLocal() as s:
        blob = (
            await s.execute(select(Document.content_ciphertext).where(Document.id == doc_id))
        ).scalar_one()
    store = _RecordingStore({"fam/blob.bin": blob})
    monkeypatch.setattr(documents_service, "get_blob_store", lambda: store)
    monkeypatch.setattr(documents_service, "blob_store_for", lambda backend, _f=lambda: store: _f())
    monkeypatch.setattr(inbound_storage, "get_blob_store", lambda: store)
    monkeypatch.setattr(inbound_storage, "blob_store_for", lambda backend: store)
    monkeypatch.setattr(blob_mutation, "blob_store_for", lambda backend: store)
    await _set(
        Document, doc_id, storage_backend="fs", storage_ref="fam/blob.bin", content_ciphertext=b""
    )
    return doc_id, store


async def test_blocked_external_blob_is_deleted_after_the_commit(
    scanning_pending, app_session, monkeypatch
):
    doc_id, store = await _external_pending_doc(scanning_pending, monkeypatch)
    out = await file_scan.scan_stored_file(
        app_session,
        "document",
        doc_id,
        scanner=ScriptedScanner("infected"),
        dispatcher=RecordingDispatcher(),
    )
    assert out == "blocked"
    assert store.deleted == []
    await run_due_blob_deletes()
    assert store.deleted == ["fam/blob.bin"]


async def test_failed_commit_never_deletes_the_blob(scanning_pending, app_session, monkeypatch):
    doc_id, store = await _external_pending_doc(scanning_pending, monkeypatch)
    real_commit = app_session.commit
    calls = {"n": 0}

    async def failing_commit():
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("database went away")
        await real_commit()

    monkeypatch.setattr(app_session, "commit", failing_commit)
    with pytest.raises(RuntimeError):
        await file_scan.scan_stored_file(
            app_session,
            "document",
            doc_id,
            scanner=ScriptedScanner("infected"),
            dispatcher=RecordingDispatcher(),
        )
    await app_session.rollback()
    doc = await app_session.get(Document, doc_id)
    assert doc.storage_ref == "fam/blob.bin" and doc.scan_status is ScanStatus.pending
    await run_due_blob_deletes()
    assert store.deleted == []


# --- the inline dispatcher seam -------------------------------------------------


async def test_inline_dispatcher_scans_only_after_successful_commit(scanning_pending, monkeypatch):
    import app.db as _appdb
    from app.tasks import InlineDispatcher, commit_and_run_followups

    _, _, doc_id = await _pending_doc(scanning_pending)
    monkeypatch.setattr(file_scan, "INLINE_SCAN", True)
    scanner = ScriptedScanner("infected")
    async with _appdb.SessionLocal() as session:
        (await session.get(Document, doc_id)).content_type = "text/changed-in-flight"
        await session.flush()
        await InlineDispatcher().scan_file(session, "document", doc_id, scanner=scanner)
        assert scanner.calls == 0
        await session.rollback()
        assert (await session.get(Document, doc_id)).content_type == "application/pdf"
        await InlineDispatcher().scan_file(session, "document", doc_id, scanner=scanner)
        assert scanner.calls == 0
        await commit_and_run_followups(session)
        assert scanner.calls == 1
        assert (await session.get(Document, doc_id)).scan_status is ScanStatus.blocked


async def test_arq_dispatcher_enqueues_a_deduped_job_after_commit(db_session):
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from app.tasks import ArqDispatcher, run_committed_followups

    class Pool:
        def __init__(self):
            self.calls = []

        async def enqueue_job(self, name, *args, **kwargs):
            self.calls.append((name, args, kwargs["_job_id"]))

    pool, file_id = Pool(), uuid.uuid4()
    await ArqDispatcher(pool).scan_file(
        db_session, "member_photo", file_id, scanner=ScriptedScanner()
    )
    assert pool.calls == []
    await db_session.commit()
    await run_committed_followups(db_session, async_sessionmaker(db_session.bind))
    assert pool.calls == [
        ("scan_file_job", ("member_photo", str(file_id)), f"scan:member_photo:{file_id}")
    ]

    class DownPool:
        async def enqueue_job(self, *args, **kwargs):
            raise ConnectionError("redis down")

    await ArqDispatcher(DownPool()).scan_file(
        db_session, "document", file_id, scanner=ScriptedScanner()
    )
    await db_session.commit()
    await run_committed_followups(db_session, async_sessionmaker(db_session.bind))


# --- the worker job ---------------------------------------------------------------


async def test_worker_job_retries_while_the_scanner_is_unreachable(scanning_pending, monkeypatch):
    from arq.worker import Retry

    from app.services import malware
    from app.worker import main as worker

    _, _, doc_id = await _pending_doc(scanning_pending)
    monkeypatch.setattr(malware, "get_scanner", lambda: ScriptedScanner("down"))

    class Pool:
        async def enqueue_job(self, *args, **kwargs):
            return None

    with pytest.raises(Retry) as caught:
        await worker.scan_file_job({"redis": Pool(), "job_try": 3}, "document", str(doc_id))
    assert caught.value.defer_score == 90_000  # min(30 * try, 300) seconds, in ms
    monkeypatch.setattr(malware, "get_scanner", lambda: ScriptedScanner("clean"))
    await worker.scan_file_job({"redis": Pool(), "job_try": 4}, "document", str(doc_id))
    import app.db as _appdb

    async with _appdb.SessionLocal() as s:
        assert (await s.get(Document, doc_id)).scan_status is ScanStatus.clean


def test_scan_job_and_sweep_are_registered_on_the_worker():
    from app.worker.main import WorkerSettings

    job = next(f for f in WorkerSettings.functions if getattr(f, "name", "") == "scan_file_job")
    assert job.max_tries == 50 and job.keep_result_s == 0
    sweep = next(
        j for j in WorkerSettings.cron_jobs if getattr(j.coroutine, "__name__", "") == "scan_sweep"
    )
    assert sweep.minute == set(range(1, 60, 2))


async def test_scan_read_reraises_a_database_error(scanning_pending, app_session, monkeypatch):
    """M-e: an unreadable blob leaves the row pending, but a database error is the upload's
    transaction failing: it must reach the caller, not be logged as an unreadable file."""
    from sqlalchemy.exc import OperationalError

    _, _, doc_id = await _pending_doc(scanning_pending)

    async def broken(session, document):
        raise OperationalError("SELECT 1", {}, Exception("synthetic database failure"))

    monkeypatch.setattr(file_scan, "load_document_blob", broken)
    with pytest.raises(OperationalError):
        await file_scan.scan_stored_file(
            app_session,
            "document",
            doc_id,
            scanner=ScriptedScanner("clean"),
            dispatcher=RecordingDispatcher(),
            commit=True,
        )


async def test_committed_unreadable_file_logs_its_error_class(
    scanning_pending, app_session, monkeypatch, caplog
):
    import logging

    from app.tasks import InlineDispatcher, commit_and_run_followups

    _, _, doc_id = await _pending_doc(scanning_pending)
    monkeypatch.setattr(file_scan, "INLINE_SCAN", True)

    async def unreadable(session, document):
        raise OSError("synthetic blob store failure")

    monkeypatch.setattr(file_scan, "load_document_blob", unreadable)
    scanner = ScriptedScanner("clean")
    await InlineDispatcher().scan_file(app_session, "document", doc_id, scanner=scanner)
    assert scanner.calls == 0
    with caplog.at_level(logging.WARNING, logger="mm.tasks"):
        await commit_and_run_followups(app_session)
    assert (await app_session.get(Document, doc_id)).scan_status is ScanStatus.pending
    assert scanner.calls == 0
    assert any(
        record.getMessage() == "committed follow-up failed (OSError)" for record in caplog.records
    )


@pytest.mark.security_foundation
@pytest.mark.parametrize("with_ticket", [False, True])
async def test_a_failed_scan_keeps_the_log_that_the_key_was_opened(scanning_pending, with_ticket):
    import app.db as _appdb
    from app.security.worker_ticket import ensure_sealing_key, seal_file_dek_ticket

    _, _, doc_id = await _pending_doc(scanning_pending)
    async with _appdb.SessionLocal() as s:
        doc = await s.get(Document, doc_id)
        # Damaged where it is stored: the key opens, the file doesn't.
        stored = await s.scalar(select(Document.content_ciphertext).where(Document.id == doc_id))
        doc.content_ciphertext = stored + b"\x00"
        family_id = doc.family_id
        assert doc.wrapped_file_dek is not None
        await s.commit()
    ticket = None
    if with_ticket:
        await ensure_sealing_key()
        ticket = seal_file_dek_ticket(
            family_id=family_id, file_id=doc_id, kind="document", file_dek=bytes(32)
        )
    opened = select(func.count(AuditLog.id)).where(
        AuditLog.action == AuditAction.key_unwrap,
        AuditLog.family_id == family_id,
        AuditLog.actor_id == file_scan.SCAN_PRINCIPAL.actor_id,
    )
    async with _appdb.SessionLocal() as s:
        before = await s.scalar(opened)
    with contextlib.suppress(Exception):
        async with _appdb.SessionLocal() as s:
            await file_scan.scan_stored_file(
                s,
                "document",
                doc_id,
                scanner=ScriptedScanner(),
                dispatcher=RecordingDispatcher(),
                worker_ticket=ticket,
            )
    async with _appdb.SessionLocal() as s:
        assert await s.scalar(opened) == before + 1
        assert (await s.get(Document, doc_id)).scan_status is ScanStatus.pending


async def test_missing_pending_photo_bytes_never_reach_scanner(scanning_pending, app_session):
    _, _, member_id = await _pending_photo(scanning_pending)
    await _set(FamilyMember, member_id, photo_ciphertext=None)
    scanner = ScriptedScanner("clean")
    with pytest.raises(LookupError, match="photo has no stored bytes"):
        await file_scan.scan_stored_file(
            app_session,
            "member_photo",
            member_id,
            scanner=scanner,
            dispatcher=RecordingDispatcher(),
        )
    assert scanner.calls == 0
    await app_session.rollback()
    assert (await app_session.get(FamilyMember, member_id)).photo_scan_status is ScanStatus.pending


@pytest.mark.security_foundation
@pytest.mark.parametrize("hosted", [False, True])
@pytest.mark.parametrize("outcome", ["limit", "down", "interrupted", "not_scanned", "unknown"])
async def test_inconclusive_verdict_never_authorizes_configured_scanner(
    scanning_pending, app_session, monkeypatch, hosted, outcome
):
    from app.config import get_settings
    from app.services.scan_gate import is_servable

    _, _, doc_id = await _pending_doc(scanning_pending)
    await _set(Document, doc_id, parse_status=ParseStatus.pending)
    monkeypatch.setattr(get_settings(), "deployment_kind", "hosted" if hosted else "self_hosted")
    monkeypatch.setattr(get_settings(), "clamav_host", "synthetic-clamd")
    monkeypatch.setattr(get_settings(), "malware_scan_fail_closed", hosted)
    redis = FakeRedis()
    redis.store[_counter_key(doc_id)] = file_scan.SCAN_INTERRUPT_MAX_TRIES - 1
    dispatcher = RecordingDispatcher()
    out = await file_scan.scan_stored_file(
        app_session,
        "document",
        doc_id,
        scanner=ScriptedScanner(outcome),
        dispatcher=dispatcher,
        redis=redis,
    )
    assert out in {"blocked", "unreachable"}
    row = await app_session.get(Document, doc_id, populate_existing=True)
    assert row.scan_status in {ScanStatus.pending, ScanStatus.blocked}
    assert not is_servable(row.scan_status)
    assert dispatcher.parsed == []


@pytest.mark.security_foundation
async def test_hosted_legacy_requeue_is_bounded(scanning_pending, app_session, monkeypatch):
    from app.config import get_settings
    from app.models.document import DocumentType
    from tests.file_safety_helpers import FIXTURE_NOW

    _, unit, member = await _ctx(scanning_pending, "legacy-batch@example.com")
    for n in range(501):
        app_session.add(
            Document(
                id=uuid.UUID(int=1000 + n),
                family_id=uuid.UUID(unit),
                member_id=uuid.UUID(member),
                filename="synthetic.bin",
                content_type="application/octet-stream",
                size_bytes=0,
                document_type=DocumentType.other,
                content_ciphertext=b"",
                scan_status=ScanStatus.not_scanned,
                created_at=FIXTURE_NOW,
                updated_at=FIXTURE_NOW,
            )
        )
    await app_session.commit()
    monkeypatch.setattr(get_settings(), "deployment_kind", "hosted")
    monkeypatch.setattr(get_settings(), "clamav_host", "synthetic-clamd")
    assert await file_scan.queue_rescan(app_session, family_id=None) == 500
    await app_session.commit()
    assert (
        await app_session.scalar(
            select(func.count())
            .select_from(Document)
            .where(Document.scan_status == ScanStatus.not_scanned)
        )
        == 1
    )
    assert (
        await app_session.scalar(
            select(func.count())
            .select_from(Document)
            .where(Document.scan_status == ScanStatus.clean)
        )
        == 0
    )
    assert await file_scan.queue_rescan(app_session, family_id=None) == 1


@pytest.mark.security_foundation
async def test_hosted_sweep_commits_legacy_queue_before_dispatch(
    scanning_pending, app_session, monkeypatch
):
    import app.db as db
    from app.config import get_settings
    from app.services.scan_gate import is_servable

    _, _, doc_id = await _stored_doc(scanning_pending)
    monkeypatch.setattr(get_settings(), "deployment_kind", "hosted")
    monkeypatch.setattr(get_settings(), "clamav_host", "synthetic-clamd")

    class Pool:
        jobs = []

        async def enqueue_job(self, name, kind, file_id, **kwargs):
            async with db.SessionLocal() as check:
                row = await check.get(Document, uuid.UUID(file_id))
                assert row.scan_status is ScanStatus.pending
                assert not is_servable(row.scan_status)
            self.jobs.append((kind, file_id))

    pool = Pool()
    assert (
        await file_scan.enqueue_due_scans(app_session, pool, older_than=dt.timedelta(hours=1)) == 1
    )
    assert pool.jobs == [("document", str(doc_id))]


@pytest.mark.security_foundation
async def test_readiness_holds_hosted_legacy_backlog(scanning_pending, app_session, monkeypatch):
    from fastapi import HTTPException

    from app.api import health
    from app.config import get_settings

    _, unit, _ = await _stored_doc(scanning_pending)
    monkeypatch.setattr(health, "engine", app_session.bind)
    monkeypatch.setattr(get_settings(), "deployment_kind", "hosted")
    monkeypatch.setattr(get_settings(), "clamav_host", "synthetic-clamd")
    with pytest.raises(HTTPException) as caught:
        await health.readyz(redis=None)
    assert (caught.value.status_code, caught.value.detail) == (
        503,
        "file safety preparation pending",
    )
    assert await file_scan.queue_rescan(app_session, family_id=uuid.UUID(unit)) == 1
    await app_session.commit()
    assert (await health.readyz(redis=None))["status"] == "ready"


@pytest.mark.pg_race
async def test_legacy_requeue_skips_busy_family_and_row(pg_race, monkeypatch, capsys):
    import json

    from sqlalchemy import select

    from app import cli
    from app.models.document import DocumentType
    from app.security.locks import acquire_family_crypto_lock
    from tests.crypto_write_cases import seed_crypto_family
    from tests.file_safety_helpers import FILE_ID, FIXTURE_NOW

    monkeypatch.setattr(cli, "SessionLocal", pg_race.observer)
    async with pg_race.observer() as setup:
        seed = await seed_crypto_family(setup)
        setup.add(
            Document(
                id=FILE_ID,
                family_id=seed.family_id,
                member_id=seed.member_id,
                filename="synthetic.bin",
                content_type="application/octet-stream",
                size_bytes=0,
                document_type=DocumentType.other,
                content_ciphertext=b"",
                scan_status=ScanStatus.not_scanned,
                created_at=FIXTURE_NOW,
                updated_at=FIXTURE_NOW,
            )
        )
        await setup.commit()
    async with pg_race.observer() as holder, pg_race.observer() as contender:
        assert await acquire_family_crypto_lock(holder, seed.family_id)
        assert await file_scan.queue_rescan(contender, family_id=seed.family_id) == 0
        await contender.rollback()
        with pytest.raises(SystemExit) as refusal:
            await cli._rescan(
                cli.build_parser().parse_args(["rescan", "--family", str(seed.family_id)])
            )
        assert refusal.value.code == 2
        assert json.loads(capsys.readouterr().out)["complete"] is False
        await holder.rollback()
        # A legacy row writer without the family lease must also be skipped, not waited on.
        await holder.scalar(select(Document).where(Document.id == FILE_ID).with_for_update())
        assert await file_scan.queue_rescan(contender, family_id=seed.family_id) == 0
        await contender.rollback()
        await holder.rollback()
        await cli._rescan(
            cli.build_parser().parse_args(["rescan", "--family", str(seed.family_id)])
        )
        assert json.loads(capsys.readouterr().out)["queued"] == 1
    async with pg_race.observer() as observer:
        assert (await observer.get(Document, FILE_ID)).scan_status is ScanStatus.pending


# --- Metadata-only imports have nothing to scan ----------------------------------


async def test_unavailable_original_never_scans_or_rescans(
    scanning_pending, app_session, monkeypatch, caplog
):
    """A metadata-only import keeps its source scan state, but no sweep, rescan, alarm or
    direct scan ever touches it; a normal pending file still enqueues and scans."""
    from app.config import get_settings
    from app.services import documents as document_service

    class Pool:
        def __init__(self):
            self.jobs = []

        async def enqueue_job(self, name, *args, _job_id=None, **_):
            self.jobs.append(args)

    _, unit, pending_missing = await _pending_doc(scanning_pending)
    _, _, legacy_missing = await _stored_doc(scanning_pending)
    _, _, normal = await _pending_doc(scanning_pending)
    for doc_id in (pending_missing, legacy_missing):
        await _set(Document, doc_id, file_available=False, content_ciphertext=b"")
    reads = []
    original = document_service.load_document_blob

    async def spy(session, document):
        reads.append(document.id)
        return await original(session, document)

    monkeypatch.setattr(file_scan, "load_document_blob", spy)
    monkeypatch.setattr(get_settings(), "deployment_kind", "hosted")
    monkeypatch.setattr(get_settings(), "scan_stuck_alarm_seconds", 0)
    monkeypatch.setattr(file_scan, "_last_alarm", {})
    monkeypatch.setattr(file_scan, "_legacy_cursor", {})
    caplog.set_level("ERROR", logger="mm.file_scan")
    pool = Pool()
    await file_scan.enqueue_due_scans(app_session, pool, older_than=dt.timedelta(seconds=0))
    assert ("document", str(normal)) in pool.jobs
    assert not any(str(d) in args for args in pool.jobs for d in (pending_missing, legacy_missing))
    alarms = [r for r in caplog.records if r.getMessage() == "scan pending too long"]
    assert [(r.kind, r.count) for r in alarms if r.kind == "document"] == [("document", 1)]
    assert await file_scan.queue_rescan(app_session, family_id=uuid.UUID(unit)) == 0
    await app_session.commit()
    scanner = ScriptedScanner("clean")
    outcome = await file_scan.scan_stored_file(
        app_session, "document", pending_missing, scanner=scanner, dispatcher=RecordingDispatcher()
    )
    assert outcome == "gone"
    assert scanner.calls == 0
    assert reads == []
    for doc_id, status in (
        (pending_missing, ScanStatus.pending),
        (legacy_missing, ScanStatus.not_scanned),
    ):
        row = await app_session.get(Document, doc_id, populate_existing=True)
        assert (row.scan_status, row.file_available) == (status, False)
    outcome = await file_scan.scan_stored_file(
        app_session, "document", normal, scanner=scanner, dispatcher=RecordingDispatcher()
    )
    assert outcome == "clean"
    assert reads == [normal]
