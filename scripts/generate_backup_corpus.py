"""Synthetic backup-restore fixtures; never use a patient database or real keys.

Uses the current writer for the seed graph, then streams additional genuine encrypted synthetic
documents to fill the production profile's exact aggregate budget. No vendor request or download.
"""

from __future__ import annotations

import argparse
import asyncio
import copy
import datetime as dt
import hashlib
import json
import os
import uuid
import zipfile
from pathlib import Path
from unittest.mock import patch

PRODUCTION_BACKUP_LIMITS = dict(
    max_members=100000,
    max_manifest_bytes=67108864,
    max_member_bytes=268435456,
    max_decoded_bytes=10737418240,
)
SOURCE_MASTER_LABEL = "dossiermd/backup-corpus/synthetic/source-master/v1"
DESTINATION_MASTER_LABEL = "dossiermd/backup-corpus/synthetic/destination-master/v1"
AT = dt.datetime(2026, 1, 15, 12, tzinfo=dt.UTC)
PRINCIPAL_NAME = "synthetic-backup-corpus"


def synthetic_id(label):
    return uuid.uuid5(uuid.NAMESPACE_URL, f"dossiermd/backup-corpus/synthetic/largest/{label}")


def digest_file(path):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while raw := source.read(65536):
            digest.update(raw)
    return digest.hexdigest()


async def seed_family(session, output):
    from mnemonic import Mnemonic

    from app.models.document import Document, DocumentType, RecordDocumentLink, ScanStatus
    from app.models.exercise import WorkoutExercise, WorkoutSession, WorkoutSet
    from app.models.family import Family, FamilyMember
    from app.models.family_key import FamilyKey
    from app.models.integration import Integration
    from app.models.measurement import Measurement, MeasurementChunk, MetricType, ObservationSource
    from app.models.record import MedicalRecord, RecordType
    from app.models.record_explanation import RecordExplanation, RecordExplanationSource
    from app.models.schedule import CalendarEvent, EventStatus, EventType
    from app.security.boundary import open_family_cipher
    from app.security.kms import LocalKMS
    from app.security.principal import Principal
    from app.security.recovery import wrap_dek
    from app.services.blobstore import FsBlobStore
    from app.services.measurement_codec import ChunkSample, pack_samples

    fid = synthetic_id("family")
    if await session.get(Family, fid) is not None:
        raise ValueError("synthetic family already exists; use a fresh disposable database")
    # These labels are public TEST inputs, never operator key material. Crypto
    # envelopes retain production random nonces/salts; freeze their hashes once.
    phrase = Mnemonic("english").to_mnemonic(hashlib.sha256(b"largest/phrase").digest())
    dek = hashlib.sha256(b"dossiermd/backup-corpus/synthetic/largest/dek").digest()
    salt, wrapped = await asyncio.to_thread(wrap_dek, dek, phrase, fid)
    source_kms = LocalKMS(hashlib.sha256(SOURCE_MASTER_LABEL.encode()).digest())
    family = Family(id=fid, name="Fictional backup corpus family", created_at=AT, updated_at=AT)
    session.add(family)
    await session.flush()
    member = FamilyMember(
        id=synthetic_id("member"),
        family_id=fid,
        display_name="Synthetic Patient",
        created_at=AT,
        updated_at=AT,
    )
    session.add_all(
        [
            member,
            FamilyKey(
                id=synthetic_id("key"),
                family_id=fid,
                wrapped_dek=source_kms.wrap(dek, aad=f"family:{fid}".encode()),
                recovery_salt=salt,
                recovery_wrapped_dek=wrapped,
                created_at=AT,
                updated_at=AT,
            ),
        ]
    )
    await session.flush()

    def row(model, label, **values):
        values = dict(id=synthetic_id(label), **values)
        if "family_id" in model.__table__.columns:
            values["family_id"] = fid
        if "member_id" in model.__table__.columns:
            values["member_id"] = member.id
        if "created_at" in model.__table__.columns:
            values.update(created_at=AT, updated_at=AT)
        return model(**values)

    principal = Principal.worker(PRINCIPAL_NAME)
    async with open_family_cipher(session, fid, principal, reason="synthetic corpus") as cipher:
        for private in [False, True]:
            label = "Private synthetic condition" if private else "Synthetic condition"
            record = row(
                MedicalRecord,
                f"record-{private}",
                record_type=RecordType.condition,
                occurred_on=AT.date(),
                exclude_from_processing=private,
            )
            record.title_ciphertext = cipher.encrypt_str(
                label, context=record.aad_context("title_ciphertext")
            )
            record.body_ciphertext = cipher.encrypt_str(
                "Fictional fixture only", context=record.aad_context("body_ciphertext")
            )
            session.add(record)
            await session.flush()
        document = row(
            Document,
            "document",
            filename="synthetic.txt",
            content_type="text/plain",
            document_type=DocumentType.other,
            # The exact plaintext length: file reads bound the stored blob by size_bytes + 29.
            size_bytes=len(b"Synthetic private file\n"),
            scan_status=ScanStatus.clean,
            exclude_from_processing=True,
            content_ciphertext=b"",
        )
        content = cipher.encrypt(
            b"Synthetic private file\n", context=document.aad_context("content_ciphertext")
        )
        document.content_ciphertext = content
        # Exercise real offloaded source bytes. The source-only directory is not
        # part of the corpus or used by recovery on the destination.
        blob_root = output / "source-blobs"
        await FsBlobStore(str(blob_root)).put("synthetic/document.bin", content)
        session.add(document)
        await session.flush()
        session.add(row(RecordDocumentLink, "link", record_id=record.id, document_id=document.id))
        reading = row(
            Measurement,
            "reading",
            measured_at=AT,
            metric_type=MetricType.weight,
            source=ObservationSource.device,
            unit="kg",
        )
        reading.value_ciphertext = cipher.encrypt_str(
            '{"value":70.5,"value2":null}', context=reading.aad_context("value_ciphertext")
        )
        session.add(reading)
        chunk = row(
            MeasurementChunk,
            "chunk",
            metric_type=MetricType.heart_rate,
            source=ObservationSource.device,
            unit="bpm",
            day=AT.date(),
            start_at=AT,
            end_at=AT,
            count=1,
        )
        chunk.payload_ciphertext = cipher.encrypt(
            pack_samples([ChunkSample(AT, 72, None)]),
            context=chunk.aad_context("payload_ciphertext"),
        )
        session.add(chunk)
        event = row(
            CalendarEvent,
            "event",
            event_type=EventType.fitness_class,
            status=EventStatus.completed,
            scheduled_for=AT.date(),
        )
        event.title_ciphertext = cipher.encrypt_str(
            "Synthetic booked class", context=event.aad_context("title_ciphertext")
        )
        session.add(event)
        integration = row(
            Integration, "connector", provider="oura", status="active", connected_at=AT
        )
        integration.credentials_ciphertext = cipher.encrypt_str(
            '{"access_token":"fictional-never-valid"}',
            context=integration.aad_context("credentials_ciphertext"),
        )
        session.add(integration)
        workout = row(WorkoutSession, "workout", performed_on=AT.date())
        workout.payload_ciphertext = cipher.encrypt_str(
            '{"title":"Synthetic workout"}', context=workout.aad_context("payload_ciphertext")
        )
        session.add(workout)
        await session.flush()
        exercise = row(WorkoutExercise, "exercise", session_id=workout.id)
        exercise.payload_ciphertext = cipher.encrypt_str(
            '{"name":"Synthetic squat"}', context=exercise.aad_context("payload_ciphertext")
        )
        session.add(exercise)
        await session.flush()
        exercise_set = row(WorkoutSet, "set", exercise_id=exercise.id)
        exercise_set.payload_ciphertext = cipher.encrypt_str(
            '{"weight":10,"reps":5}', context=exercise_set.aad_context("payload_ciphertext")
        )
        session.add(exercise_set)
        explanation = row(
            RecordExplanation,
            "explanation",
            state="stale",
            safe_reason="cancelled",
            selection_key="synthetic",
            schema_version=1,
            prompt_version="synthetic",
            library_version="synthetic",
            evidence_builder_version="synthetic",
            generation_token=synthetic_id("generation"),
        )
        explanation.request_ciphertext = cipher.encrypt_str(
            "{}", context=explanation.aad_context("request_ciphertext")
        )
        session.add(explanation)
        await session.flush()
        session.add(
            row(
                RecordExplanationSource,
                "explanation-source",
                explanation_id=explanation.id,
                kind="record",
                source_id=record.id,
                ordinal=0,
            )
        )
        await session.flush()
    await session.commit()
    return fid, phrase


async def write_largest(session, path, manifest, blobs, *, limits, family_id):
    from app.security.boundary import open_family_cipher
    from app.security.field_aad import field_aad
    from app.security.principal import Principal

    rows = manifest["tables"]["documents"]
    template = rows[0]
    # Full-size blobs followed by one partial blob, including manifest overhead.
    count = (limits["max_decoded_bytes"] + limits["max_member_bytes"] - 1) // limits[
        "max_member_bytes"
    ]
    bulk = []
    for number in range(count):
        row = copy.deepcopy(template)
        row.update(
            id=str(synthetic_id(f"bulk-{number}")),
            filename=f"synthetic-{number}.bin",
            content_type="application/octet-stream",
            storage_backend="db",
            storage_ref=None,
            size_bytes=limits["max_member_bytes"] - 29,
        )
        row["content_path"] = f"documents/{row['id']}.bin"
        bulk.append(row)
    rows.extend(bulk)
    manifest["counts"]["documents"] = len(rows)
    sizes = [limits["max_member_bytes"]] * len(bulk)
    for _ in range(10):
        raw = json.dumps(manifest, separators=(",", ":")).encode()
        last = (
            limits["max_decoded_bytes"] - len(raw) - sum(map(len, blobs.values())) - sum(sizes[:-1])
        )
        if not 29 < last <= limits["max_member_bytes"]:
            raise ValueError("configured corpus cannot fit the production profile")
        if sizes[-1] == last:
            break
        sizes[-1] = last
        bulk[-1]["size_bytes"] = last - 29
    else:
        raise ValueError("manifest byte accounting did not converge")
    if len(raw) > limits["max_manifest_bytes"] or 1 + len(rows) > limits["max_members"]:
        raise ValueError("configured family exceeds the reviewed production profile")
    async with open_family_cipher(
        session, family_id, Principal.worker(PRINCIPAL_NAME), reason="synthetic largest corpus"
    ) as cipher:
        with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as archive:
            archive.writestr("manifest.json", raw)
            for name, value in blobs.items():
                archive.writestr(name, value)
            for row, size in zip(bulk, sizes, strict=True):
                plaintext = hashlib.shake_256(row["id"].encode()).digest(size - 29)
                encrypted = cipher.encrypt(
                    plaintext, context=field_aad("document", row["id"], "content_ciphertext")
                )
                del plaintext
                if len(encrypted) != size:
                    raise ValueError("cipher framing differs from the reviewed corpus profile")
                with archive.open(row["content_path"], "w", force_zip64=True) as target:
                    for offset in range(0, size, 65536):
                        target.write(memoryview(encrypted)[offset : offset + 65536])
                del encrypted
    await session.commit()


async def emit_corpus(session, output, *, limits=PRODUCTION_BACKUP_LIMITS):
    from app.backup.archive import create_backup_archive
    from app.config import get_settings
    from app.models.document import Document
    from app.security.boundary import open_family_cipher
    from app.security.kms import LocalKMS
    from app.security.principal import Principal

    output.mkdir(parents=True, exist_ok=True)
    path = output / "backup.zip"
    if path.exists() or (output / "expected.json").exists():
        raise ValueError("refusing to overwrite a corpus")
    principal = Principal.worker(PRINCIPAL_NAME)
    kms = LocalKMS(hashlib.sha256(SOURCE_MASTER_LABEL.encode()).digest())
    # The generator is a standalone test tool; no production KMS configuration or
    # nonce generation is changed. Never reuse these public labels for patient data.
    settings = get_settings()
    with (
        patch("app.security.boundary.get_kms", return_value=kms),
        patch.object(settings, "blob_backend", "fs"),
        patch.object(settings, "blob_fs_root", str(output / "source-blobs")),
    ):
        fid, phrase = await seed_family(session, output)
        async with open_family_cipher(session, fid, principal, reason="synthetic source offload"):
            document = await session.get(Document, synthetic_id("document"))
            document.storage_backend, document.storage_ref = "fs", "synthetic/document.bin"
            document.content_ciphertext = b""
            await session.flush()
        await session.commit()
        spool, _ = await create_backup_archive(session, fid, principal)
        await session.commit()
        with spool, zipfile.ZipFile(spool) as archive:
            manifest = json.loads(archive.read("manifest.json"))
            blobs = {
                name: archive.read(name) for name in archive.namelist() if name != "manifest.json"
            }
        await write_largest(session, path, manifest, blobs, limits=limits, family_id=fid)
    with zipfile.ZipFile(path) as archive:
        entries = archive.infolist()
        actual = dict(
            members=len(entries),
            decoded_bytes=sum(e.file_size for e in entries),
            manifest_bytes=archive.getinfo("manifest.json").file_size,
            largest_member_bytes=max(e.file_size for e in entries if e.filename != "manifest.json"),
        )
    if actual["decoded_bytes"] != limits["max_decoded_bytes"]:
        raise ValueError("corpus does not fill the configured decoded-byte ceiling")
    metadata = dict(
        family_id=str(fid),
        recovery_code=phrase,
        source_master_key_label=SOURCE_MASTER_LABEL,
        destination_master_key_label=DESTINATION_MASTER_LABEL,
        synthetic_only=True,
        fixed_data_timestamp=AT.isoformat(),
        sha256=digest_file(path),
        configured_support_ceiling=limits,
        actual_inventory=actual,
        row_ids={name: [r["id"] for r in rows] for name, rows in manifest["tables"].items()},
        medical_plaintexts=["Synthetic condition", "Private synthetic condition"],
        original_document_sha256=hashlib.sha256(b"Synthetic private file\n").hexdigest(),
    )
    (output / "expected.json").write_text(json.dumps(metadata, indent=2) + "\n")
    return metadata


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    url = os.environ.get("DM_TEST_DATABASE_URL", "")
    if not url.startswith("postgresql+asyncpg://"):
        parser.error("explicit disposable migrated DM_TEST_DATABASE_URL required")

    async def run():
        from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

        engine = create_async_engine(url)
        try:
            async with async_sessionmaker(engine, expire_on_commit=False)() as session:
                await emit_corpus(session, args.out)
        finally:
            await engine.dispose()

    asyncio.run(run())


if __name__ == "__main__":
    main()
