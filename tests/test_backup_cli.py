"""Actual CLI error mapping cannot echo archive/runner/crypto failures."""

import argparse
from unittest.mock import AsyncMock

import pytest

from app import cli
from app.backup.limits import BackupValidationError
from app.security.recovery import generate_recovery_code


@pytest.mark.parametrize(
    "failure,message",
    [
        (
            BackupValidationError(),
            "this file is damaged, or is not a backup this version can restore",
        ),
        (
            BackupValidationError("input_limit_exceeded"),
            "the backup holds more than a restore accepts",
        ),
        (
            BackupValidationError("runner_unavailable"),
            "the isolated process that checks a backup did not run or did not finish; "
            "check it, and the free disk space",
        ),
        (
            BackupValidationError("runner_busy"),
            "another restore is running; try again when it has finished",
        ),
        (OSError("secret synthetic path"), "backup restore failed."),
        (TimeoutError(), "backup restore failed."),
    ],
)
async def test_cli_admission_failure_is_fixed_and_precedes_session(
    tmp_path, monkeypatch, capsys, failure, message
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
    assert capsys.readouterr().err == f"error: {message}\n"
    assert session.call_count == 0


pytestmark = pytest.mark.usefixtures("host_restore_runner")


pytest_plugins = ["tests.backup_cases"]


@pytest.mark.parametrize("failure", ["wrong-phrase", "late-write"])
async def test_cli_admitted_failure_rolls_back_every_restore_row(
    backup_case, failure, monkeypatch, tmp_path, capsys
):
    from sqlalchemy import event
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from app.backup import archive
    from app.models.document import Document

    case = backup_case
    path = tmp_path / "source.zip"
    path.write_bytes(case.encode(case.manifest))
    factory = async_sessionmaker(case.destination.bind, expire_on_commit=False)
    monkeypatch.setattr(cli, "SessionLocal", factory)
    before = await case.snapshot_destination()
    calls = 0
    original = archive._unwrap_v3_recovery_sync

    def observed(*args):
        nonlocal calls
        calls += 1
        return original(*args)

    monkeypatch.setattr(archive, "_unwrap_v3_recovery_sync", observed)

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


@pytest.mark.parametrize(
    ("flags", "refused"),
    [
        (["--storage-mb", "3"], "--member-seats"),
        (["--member-seats", "2"], "--storage-mb"),
        (["--member-seats", "2", "--storage-mb", "3"], None),
    ],
)
async def test_restore_takes_the_familys_limits_from_its_flags(
    backup_case, monkeypatch, tmp_path, capsys, flags, refused
):
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from app.config import get_settings
    from app.models.family import Family

    case = backup_case
    # Defaults that admit no person and no file.
    monkeypatch.setattr(get_settings(), "default_member_seats", 0)
    monkeypatch.setattr(get_settings(), "default_storage_mb", 0)
    path = tmp_path / "source.zip"
    path.write_bytes(case.encode(case.manifest))
    factory = async_sessionmaker(case.destination.bind, expire_on_commit=False)
    monkeypatch.setattr(cli, "SessionLocal", factory)
    monkeypatch.setattr("app.db.SessionLocal", factory)
    before = await case.snapshot_destination()
    args = cli.build_parser().parse_args(
        ["restore", "--in", str(path), "--recovery-code", case.phrase, *flags]
    )
    if refused:
        with pytest.raises(SystemExit) as error:
            await cli._restore(args)
        assert error.value.code == 1
        assert f"set a higher limit with {refused}\n" in capsys.readouterr().err
        assert await case.snapshot_destination() == before
        return
    await cli._restore(args)
    async with factory() as session:
        family = await session.get(Family, case.family_id)
    assert (family.member_seats, family.storage_quota_bytes) == (2, 3 * 1024 * 1024)


@pytest.mark.parametrize("value", ["0", "-1", "many"])
@pytest.mark.parametrize("flag", ["--member-seats", "--storage-mb"])
def test_restore_refuses_a_limit_below_one(flag, value, capsys):
    with pytest.raises(SystemExit) as error:
        cli.build_parser().parse_args(["restore", "--in", "b.zip", flag, value])
    assert error.value.code == 2
    assert flag in capsys.readouterr().err
