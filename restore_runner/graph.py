"""Pure graph admission using a parent-reviewed serialized schema, not models."""

import base64
import datetime
import math
import uuid
from typing import Any

from app.backup.limits import BackupValidationError


def _value(value: Any, rule: dict[str, Any]) -> None:
    if value is None:
        if not rule["nullable"]:
            raise BackupValidationError()
        return
    kind = rule["kind"]
    if kind == "bytes":
        if not isinstance(value, str):
            raise BackupValidationError()
        base64.b64decode(value, validate=True)
    elif kind == "uuid":
        if not isinstance(value, str) or str(uuid.UUID(value)) != value:
            raise BackupValidationError()
    elif kind in {"date", "datetime", "time"}:
        getattr(datetime, kind).fromisoformat(value)
    elif kind == "bool":
        if type(value) is not bool:
            raise BackupValidationError()
    elif kind == "int":
        if type(value) is not int or not -(2 ** (rule["bits"] - 1)) <= value < 2 ** (
            rule["bits"] - 1
        ):
            raise BackupValidationError()
    elif kind == "float":
        if type(value) not in {int, float} or not math.isfinite(value):
            raise BackupValidationError()
    elif kind in {"measurement_provenance", "privacy_latch"}:
        # The parent validates this exact measurement spelling against its unit registry,
        # discarding malformed metadata. Unknown hub ancestry becomes restricted in
        # the parent. Container/JSON budgets still bound both inputs.
        pass
    elif kind == "str":
        if (
            not isinstance(value, str)
            or "\x00" in value
            or rule.get("length")
            and len(value) > rule["length"]
        ):
            raise BackupValidationError()
    elif kind == "enum":
        if value not in rule["values"]:
            raise BackupValidationError()
    elif kind == "json":
        if not isinstance(value, dict if rule["object"] else list):
            raise BackupValidationError()
    else:
        raise BackupValidationError()


def check_graph(manifest: dict[str, Any], names: set[str], descriptor: dict[str, Any]) -> None:
    try:
        _check(manifest, names, descriptor)
    except BackupValidationError:
        raise
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        raise BackupValidationError() from None


def _check(manifest: dict[str, Any], names: set[str], descriptor: dict[str, Any]) -> None:
    fmt = manifest.get("format")
    v3 = fmt == "dossiermd.backup.v3"
    # The inline (single JSON) shape: v1, or v3 written without the tables envelope, as
    # app/backup/validation.py reads it.
    v1 = fmt == "dossiermd.backup.v1" or (v3 and "tables" not in manifest)
    if (
        fmt not in {"dossiermd.backup.v1", "dossiermd.backup.v2", "dossiermd.backup.v3"}
        or manifest.get("encrypted") is not True
    ):
        raise BackupValidationError()
    allowed = {"format", "encrypted", "family", "key", "created_at", "counts"} | (
        {"members", "records", "documents", "record_document_links"} if v1 else {"tables"}
    )
    if (
        manifest.keys() - allowed
        or set(manifest["family"]) != {"id", "name"}
        or not isinstance(manifest["key"], dict)
    ):
        raise BackupValidationError()
    family = manifest["family"]["id"]
    uuid.UUID(family)
    if (
        not isinstance(manifest["family"]["name"], str)
        or len(manifest["family"]["name"]) > 200
        or "\x00" in manifest["family"]["name"]
    ):
        raise BackupValidationError()
    if v3:
        v3_keys = {
            "custody_mode",
            "key_epoch",
            "pub_vault",
            "pub_vault_sig",
            "pub_vault_private",
            "pub_vault_private_sig",
            "recovery_salt",
            "recovery_wrapped_dek",
            "strict_tno",
        }
        key_obj = manifest["key"]
        # The key commitments are absent from backups made before they existed.
        if (
            not v3_keys <= set(key_obj) <= v3_keys | {"kc_std", "kc_priv"}
            or key_obj["custody_mode"] != "tno_v3"
            or type(key_obj["key_epoch"]) is not int
            or key_obj["key_epoch"] < 1
            or type(key_obj["strict_tno"]) is not bool
        ):
            raise BackupValidationError()
        for bkey in (
            "pub_vault",
            "pub_vault_sig",
            "pub_vault_private",
            "pub_vault_private_sig",
            "recovery_salt",
            "recovery_wrapped_dek",
        ):
            if key_obj[bkey] is not None:
                base64.b64decode(key_obj[bkey], validate=True)
        for kc in ("kc_std", "kc_priv"):
            raw = key_obj.get(kc)
            if raw is not None and (
                not isinstance(raw, str) or len(base64.b64decode(raw, validate=True)) != 32
            ):
                raise BackupValidationError()
    else:
        if set(manifest["key"]) != {"recovery_salt", "recovery_wrapped_dek"}:
            raise BackupValidationError()
        salt = base64.b64decode(manifest["key"]["recovery_salt"], validate=True)
        wrapped = base64.b64decode(manifest["key"]["recovery_wrapped_dek"], validate=True)
        if len(salt) != 16 or not (len(wrapped) == 60 or len(wrapped) == 61 and wrapped[0] == 1):
            raise BackupValidationError()
    if "created_at" in manifest:
        datetime.datetime.fromisoformat(manifest["created_at"])
    tables = (
        {
            name: manifest.get(key, [])
            for name, key in [
                ("family_members", "members"),
                ("medical_records", "records"),
                ("documents", "documents"),
                ("record_document_links", "record_document_links"),
            ]
        }
        if v1
        else manifest["tables"]
    )
    if not isinstance(tables, dict) or tables.keys() - descriptor.keys():
        raise BackupValidationError()
    ids = {"families": {family}}
    paths = set()
    for table, schema in descriptor.items():
        values = tables.get(table, [])
        if not isinstance(values, list):
            raise BackupValidationError()
        seen = ids[table] = set()
        for row in values:
            if not isinstance(row, dict):
                raise BackupValidationError()
            permitted = set(schema["fields"])
            if table == "documents" and not v1:
                permitted.discard("content_ciphertext")
                permitted.add("content_path")
            permitted |= set(schema["discard"])
            if table == "integrations":
                permitted.add("credentials_ciphertext")
                if "credentials_ciphertext" in row:
                    value = row["credentials_ciphertext"]
                    if (
                        not isinstance(value, str)
                        or len(value) > 1398104
                        or len(base64.b64decode(value, validate=True)) > 1048576
                    ):
                        raise BackupValidationError()
            if row.keys() - permitted:
                raise BackupValidationError()
            for field, rule in schema["fields"].items():
                if field in row:
                    _value(row[field], rule)
                elif (
                    rule["required"]
                    and not (
                        v1
                        and (
                            field == "family_id"
                            or table == "record_document_links"
                            and field == "id"
                        )
                    )
                    and not (table == "documents" and field == "content_ciphertext" and not v1)
                ):
                    raise BackupValidationError()
            if (
                "family_id" in schema["fields"]
                and row.get("family_id", family if v1 else None) != family
            ):
                raise BackupValidationError()
            row_id = row.get("id")
            if row_id is not None:
                if row_id in seen:
                    raise BackupValidationError()
                seen.add(row_id)
            if table == "documents" and "content_path" in row:
                path = row["content_path"]
                if path != f"documents/{row_id}.bin" or path not in names or path in paths:
                    raise BackupValidationError()
                paths.add(path)
    if names != paths:
        raise BackupValidationError()
    for table, rows in tables.items():
        for rule in descriptor[table]["unique"]:
            seen_unique = set()
            for supplied in rows:
                row = descriptor[table]["defaults"] | supplied
                if rule[
                    "predicate"
                ] == "treatment_cycle_id IS NOT NULL AND status = 'scheduled'" and (
                    row.get("treatment_cycle_id") is None or row.get("status") != "scheduled"
                ):
                    continue
                key = tuple(row.get(field) for field in rule["fields"])
                if any(value is None for value in key):
                    continue
                if key in seen_unique:
                    raise BackupValidationError()
                seen_unique.add(key)
        for row in rows:
            if table == "record_document_links" and (row.get("document_id") is None) == (
                row.get("collection_id") is None
            ):
                raise BackupValidationError()
            if table == "member_relationships" and row["from_member_id"] == row["to_member_id"]:
                raise BackupValidationError()
            if table == "record_explanations" and (
                row.get("state", "queued")
                not in {"queued", "working", "ready", "basic", "historical", "stale", "failed"}
                or not 0 <= row.get("inference_attempts", 0) <= 2
            ):
                raise BackupValidationError()
            if table == "record_explanation_sources":
                target = {
                    "record": "medical_records",
                    "document": "documents",
                    "lab_panel": "lab_panels",
                    "supplement": "supplements",
                }.get(row["kind"])
                if target is None or row["source_id"] not in ids[target]:
                    raise BackupValidationError()
    counts = manifest.get("counts", {})
    if (
        not isinstance(counts, dict)
        or counts.keys() - descriptor.keys()
        or any(type(n) is not int or n != len(tables.get(t, [])) for t, n in counts.items())
    ):
        raise BackupValidationError()
    for table, rows in tables.items():
        for row in rows:
            for field, target in descriptor[table]["foreign_keys"].items():
                value = row.get(field)
                if (
                    value is not None
                    and value not in ids[target]
                    and field not in descriptor[table]["fixups"]
                ):
                    raise BackupValidationError()
