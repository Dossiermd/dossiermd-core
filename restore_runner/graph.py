"""Field checks against a parent-reviewed serialized schema, not models.

How rows relate (ids, links, unique keys, counts, files) is checked by the parent alone, in
app/backup/validation.py: it must never take the child's word for it."""

import base64
import datetime
import math
import uuid
from typing import Any

from app.backup.limits import BACKUP_FORMAT, BackupValidationError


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


ENVELOPE = {"format", "encrypted", "family", "key", "created_at", "counts"}
KEY_FIELDS = {
    "custody_mode",
    "key_epoch",
    "pub_vault",
    "pub_vault_sig",
    "pub_vault_private",
    "pub_vault_private_sig",
    "recovery_salt",
    "recovery_wrapped_dek",
    "strict_tno",
    "kc_std",
    "kc_priv",
}


def check_manifest(manifest: dict[str, Any], descriptor: dict[str, Any]) -> list[str]:
    """The tables that have rows, in the parent's order."""
    try:
        return _check_manifest(manifest, descriptor)
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        raise BackupValidationError() from None


def _check_manifest(manifest: dict[str, Any], descriptor: dict[str, Any]) -> list[str]:
    if (
        set(manifest) != ENVELOPE
        or manifest["format"] != BACKUP_FORMAT
        or manifest["encrypted"] is not True
    ):
        raise BackupValidationError()
    family, key, counts = manifest["family"], manifest["key"], manifest["counts"]
    if set(family) != {"id", "name"} or str(uuid.UUID(family["id"])) != family["id"]:
        raise BackupValidationError()
    if (
        not isinstance(family["name"], str)
        or len(family["name"]) > 200
        or "\x00" in family["name"]
        or set(key) != KEY_FIELDS
        or key["custody_mode"] != "tno_v3"
        or type(key["key_epoch"]) is not int
        or key["key_epoch"] < 1
        or type(key["strict_tno"]) is not bool
    ):
        raise BackupValidationError()
    for field in KEY_FIELDS - {"custody_mode", "key_epoch", "strict_tno"}:
        if key[field] is not None:
            decoded = base64.b64decode(key[field], validate=True)
            if field.startswith("kc_") and len(decoded) != 32:
                raise BackupValidationError()
    datetime.datetime.fromisoformat(manifest["created_at"])
    if set(counts) - set(descriptor) or any(type(n) is not int or n < 0 for n in counts.values()):
        raise BackupValidationError()
    return [table for table in descriptor if counts.get(table)]


def check_row(row: dict[str, Any], schema: dict[str, Any]) -> None:
    try:
        permitted = schema["fields"].keys() | ({"content_path"} if schema["file"] else set())
        if row.keys() - permitted:
            raise BackupValidationError()
        for field, rule in schema["fields"].items():
            if field in row:
                _value(row[field], rule)
            elif rule["required"]:
                raise BackupValidationError()
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        raise BackupValidationError() from None
