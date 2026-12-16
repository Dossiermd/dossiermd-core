"""Actual CLI error mapping cannot echo archive/runner/crypto failures."""

import argparse
from unittest.mock import AsyncMock

import pytest

from app import cli
from app.backup.limits import BackupValidationError
from app.security.recovery import generate_recovery_code


@pytest.mark.parametrize(
    "failure",
    [
        BackupValidationError(),
        BackupValidationError("input_limit_exceeded"),
        OSError("secret synthetic path"),
        TimeoutError(),
    ],
)
async def test_cli_admission_failure_is_fixed_and_precedes_session(
    tmp_path, monkeypatch, capsys, failure
):
    path = tmp_path / "source"
    path.write_bytes(b"{}")
    admission = AsyncMock(side_effect=failure)
    monkeypatch.setattr("app.backup.runner.prepare_backup_restore", admission)
    session = AsyncMock(side_effect=AssertionError("destination opened before admission"))
    monkeypatch.setattr(cli, "SessionLocal", session)
    args = argparse.Namespace(recovery_code=generate_recovery_code(), **{"in": str(path)})
    with pytest.raises(SystemExit) as result:
        await cli._restore(args)
    assert result.value.code == 1
    assert capsys.readouterr().err == "error: backup restore failed.\n"
    assert session.call_count == 0


pytestmark = pytest.mark.usefixtures("host_restore_runner")


pytest_plugins = ["tests.backup_cases"]


@pytest.mark.parametrize("failure", ["wrong-phrase", "late-write"])
@pytest.mark.parametrize("backup_case", ["v2"], indirect=True)
async def test_cli_admitted_failure_rolls_back_every_restore_row(
    backup_case, failure, monkeypatch, tmp_path, capsys
):
    from sqlalchemy import event
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from app.models.document import Document
    from app.security import recovery

    case = backup_case
    path = tmp_path / "source.zip"
    path.write_bytes(case.encode(case.manifest))
    factory = async_sessionmaker(case.destination.bind, expire_on_commit=False)
    monkeypatch.setattr(cli, "SessionLocal", factory)
    before = await case.snapshot_destination()
    calls = 0
    original = recovery.unwrap_dek_prepared

    def observed(prepared):
        nonlocal calls
        calls += 1
        return original(prepared)

    monkeypatch.setattr(recovery, "unwrap_dek_prepared", observed)

    # Exercise a real insertion failure after earlier family/key/record flushes.
    def fail_document(mapper, connection, target):
        from sqlalchemy.exc import IntegrityError

        raise IntegrityError("synthetic late write", {}, Exception("synthetic"))

    if failure == "late-write":
        event.listen(Document, "before_insert", fail_document)
    try:
        args = cli.build_parser().parse_args(
            [
                "restore",
                "--in",
                str(path),
                "--recovery-code",
                generate_recovery_code() if failure == "wrong-phrase" else case.phrase,
            ]
        )
        with pytest.raises(SystemExit) as error:
            await cli._restore(args)
        assert error.value.code == 1
        assert capsys.readouterr().err == "error: backup restore failed.\n"
        assert calls == 1
        assert await case.snapshot_destination() == before
    finally:
        if failure == "late-write":
            event.remove(Document, "before_insert", fail_document)
