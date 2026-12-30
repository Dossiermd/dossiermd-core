"""Fixed operator backup budgets; safe to import in the credential-free runner."""

from dataclasses import dataclass

BACKUP_FORMAT = "dossiermd.backup.v4"
MAX_ZIP_MEMBERS = 100_000
MAX_MANIFEST_BYTES = 1024 * 1024
# One row: a document's text or a waiting import can be tens of megabytes.
MAX_ROW_BYTES = 64 * 1024 * 1024
MAX_ROWS = 5_000_000
MAX_MEMBER_BYTES = 256 * 1024 * 1024
MAX_DECODED_BYTES = 10 * 1024 * 1024 * 1024
MAX_JSON_DEPTH = 64
MAX_FRAME_BYTES = 1024 * 1024


class BackupValidationError(ValueError):
    def __init__(self, code: str = "invalid_backup") -> None:
        self.code = (
            code
            if code
            in {
                "invalid_backup",
                "input_limit_exceeded",
                "restore_unavailable",
                "runner_unavailable",
                "runner_busy",
            }
            else "invalid_backup"
        )
        super().__init__(self.code)


@dataclass(frozen=True)
class BackupLimits:
    max_members: int = MAX_ZIP_MEMBERS
    max_manifest_bytes: int = MAX_MANIFEST_BYTES
    max_row_bytes: int = MAX_ROW_BYTES
    max_rows: int = MAX_ROWS
    max_member_bytes: int = MAX_MEMBER_BYTES
    max_decoded_bytes: int = MAX_DECODED_BYTES
    max_json_depth: int = MAX_JSON_DEPTH
    max_frame_bytes: int = MAX_FRAME_BYTES


@dataclass
class DecodeBudget:
    max_bytes: int
    used: int = 0

    def consume(self, size: int) -> None:
        if size < 0 or size > self.max_bytes - self.used:
            raise BackupValidationError("input_limit_exceeded")
        self.used += size
