"""Synthetic backup-restore fixtures; never use a patient database or real keys.

For --mode pre-package, copy this file into a detached worktree at the last revision with the
old backup writers and pass that revision as --old-writer-revision. It uses that checkout's
real v1/v2 writers. --mode largest uses the current writer for the seed graph, then streams
additional genuine encrypted synthetic documents to fill the production profile's exact
aggregate budget. No git subprocess, vendor request or download.
"""

from __future__ import annotations

import argparse
import asyncio
import copy
import datetime as dt
import hashlib
import json
import os
import re
import shutil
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


def pre_package_revision(root, expected):
    refusal = "require a detached worktree at the old-writer revision"
    if not re.fullmatch(r"[0-9a-f]{40}", expected or ""):
        raise ValueError("--old-writer-revision must be a full 40-character commit hash")
    dotgit = root / ".git"
    if dotgit.is_file():
        value = dotgit.read_text().strip()
        if not value.startswith("gitdir: "):
            raise ValueError(refusal)
        dotgit = root / value.removeprefix("gitdir: ")
    revision = (dotgit / "HEAD").read_text().strip()
    if revision != expected:
        raise ValueError(refusal)
    return revision


def synthetic_id(mode, label):
    return uuid.uuid5(uuid.NAMESPACE_URL, f"dossiermd/backup-corpus/synthetic/{mode}/{label}")


def digest_file(path):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while raw := source.read(65536):
            digest.update(raw)
    return digest.hexdigest()


async def seed_family(session, mode, output):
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

    fid = synthetic_id(mode, "family")
    if await session.get(Family, fid) is not None:
        raise ValueError("synthetic family already exists; use a fresh disposable database")
    # These labels are public TEST inputs, never operator key material. Crypto
    # envelopes retain production random nonces/salts; freeze their hashes once.
    phrase = Mnemonic("english").to_mnemonic(hashlib.sha256(f"{mode}/phrase".encode()).digest())
    dek = hashlib.sha256(f"dossiermd/backup-corpus/synthetic/{mode}/dek".encode()).digest()
    salt, wrapped = await asyncio.to_thread(wrap_dek, dek, phrase, fid)
    source_kms = LocalKMS(hashlib.sha256(SOURCE_MASTER_LABEL.encode()).digest())
    family = Family(id=fid, name="Fictional backup corpus family", created_at=AT, updated_at=AT)
    session.add(family)
    await session.flush()
    member = FamilyMember(
        id=synthetic_id(mode, "member"),
        family_id=fid,
        display_name="Synthetic Patient",
        created_at=AT,
        updated_at=AT,
    )
    session.add_all(
        [
            member,
            FamilyKey(
                id=synthetic_id(mode, "key"),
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
        values = dict(id=synthetic_id(mode, label), **values)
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
            generation_token=synthetic_id(mode, "generation"),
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


def detail_for(manifest):
    tables = manifest.get("tables")
    if tables is None:
        tables = {
            "family_members": manifest["members"],
            "medical_records": manifest["records"],
            "documents": manifest["documents"],
            "record_document_links": manifest.get("record_document_links", []),
        }
    return dict(
        row_ids={
            name: [r["id"] for r in rows if "id" in r]
            for name, rows in tables.items()
            if name != "record_document_links" or "tables" in manifest
        },
        link_endpoints=sorted(
            [r["record_id"], r["document_id"]] for r in tables.get("record_document_links", [])
        ),
        medical_plaintexts=["Synthetic condition", "Private synthetic condition"],
        original_document_sha256=hashlib.sha256(b"Synthetic private file\n").hexdigest(),
    )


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
            id=str(synthetic_id("largest", f"bulk-{number}")),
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


async def emit_corpus(session, output, *, mode, source_revision="current", limits=None):
    from app.backup.archive import create_backup, create_backup_archive
    from app.config import get_settings
    from app.models.document import Document
    from app.security.boundary import open_family_cipher
    from app.security.kms import LocalKMS
    from app.security.principal import Principal

    output.mkdir(parents=True, exist_ok=True)
    if any(
        (output / name).exists() for name in ["expected.json", "v1.json", "v2.zip", "backup.zip"]
    ):
        raise ValueError("refusing to overwrite a frozen corpus")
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
        fid, phrase = await seed_family(session, mode, output)
        metadata = dict(
            source_revision=source_revision,
            family_id=str(fid),
            recovery_code=phrase,
            source_master_key_label=SOURCE_MASTER_LABEL,
            destination_master_key_label=DESTINATION_MASTER_LABEL,
            synthetic_only=True,
            fixed_data_timestamp=AT.isoformat(),
            generation_command=(
                "PYTHONPATH=$PWD python scripts/generate_backup_corpus.py "
                f"--mode {mode} --out {output}"
            ),
        )
        if mode == "pre-package":
            v1 = await create_backup(session, fid, principal)
            await session.commit()
            (output / "v1.json").write_text(json.dumps(v1, separators=(",", ":")))
        # Historical v1 copied the DB column directly. Capture that valid source
        # first, then move the SAME ciphertext to FS for the v2 source snapshot.
        async with open_family_cipher(session, fid, principal, reason="synthetic source offload"):
            document = await session.get(Document, synthetic_id(mode, "document"))
            document.storage_backend, document.storage_ref = "fs", "synthetic/document.bin"
            document.content_ciphertext = b""
            await session.flush()
        await session.commit()
        spool, _ = await create_backup_archive(session, fid, principal)
        await session.commit()
        try:
            with zipfile.ZipFile(spool) as archive:
                manifest = json.loads(archive.read("manifest.json"))
                if mode == "largest":
                    blobs = {
                        name: archive.read(name)
                        for name in archive.namelist()
                        if name != "manifest.json"
                    }
            path = output / ("v2.zip" if mode == "pre-package" else "backup.zip")
            if mode == "pre-package":
                spool.seek(0)
                with path.open("wb") as target:
                    shutil.copyfileobj(spool, target, 65536)
            else:
                limits = limits or PRODUCTION_BACKUP_LIMITS
                await write_largest(session, path, manifest, blobs, limits=limits, family_id=fid)
        finally:
            spool.close()
        if mode == "pre-package":
            metadata["artifacts"] = {
                "v1": dict(sha256=digest_file(output / "v1.json"), **detail_for(v1)),
                "v2": dict(sha256=digest_file(path), **detail_for(manifest)),
            }
        else:
            with zipfile.ZipFile(path) as archive:
                entries = archive.infolist()
                actual = dict(
                    members=len(entries),
                    decoded_bytes=sum(e.file_size for e in entries),
                    manifest_bytes=archive.getinfo("manifest.json").file_size,
                    largest_member_bytes=max(
                        e.file_size for e in entries if e.filename != "manifest.json"
                    ),
                )
            if actual["decoded_bytes"] != limits["max_decoded_bytes"]:
                raise ValueError("corpus does not fill the configured decoded-byte ceiling")
            metadata.update(
                sha256=digest_file(path),
                configured_support_ceiling=limits,
                actual_inventory=actual,
                **detail_for(manifest),
            )
        (output / "expected.json").write_text(json.dumps(metadata, indent=2) + "\n")
        return metadata


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["pre-package", "largest"], required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--old-writer-revision", help="pre-package: the checkout's full hash")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    revision = (
        pre_package_revision(root, args.old_writer_revision)
        if args.mode == "pre-package"
        else "current"
    )
    url = os.environ.get("DM_TEST_DATABASE_URL", "")
    if not url.startswith("postgresql+asyncpg://"):
        parser.error("explicit disposable migrated DM_TEST_DATABASE_URL required")

    async def run():
        from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

        engine = create_async_engine(url)
        try:
            async with async_sessionmaker(engine, expire_on_commit=False)() as session:
                await emit_corpus(session, args.out, mode=args.mode, source_revision=revision)
        finally:
            await engine.dispose()

    asyncio.run(run())


if __name__ == "__main__":
    main()
