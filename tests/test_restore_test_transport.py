"""Data-path tests must keep their real admission checks without an operator runtime."""

import io
from types import SimpleNamespace

import pytest

from app.backup.limits import BackupValidationError
from app.backup.runner import prepare_backup_restore
from tests.restore_helpers import host_restore_runner


@pytest.mark.parametrize("strict", [False, True])
@pytest.mark.parametrize("image", ["", "sha256:" + "a" * 64])
async def test_data_path_admission_is_in_process_even_in_strict_selection(
    monkeypatch, tmp_path_factory, strict, image
):
    request = SimpleNamespace(config=SimpleNamespace(getoption=lambda _: strict))
    monkeypatch.setenv("DM_TEST_RESTORE_RUNNER_IMAGE", image)

    async def no_process(*args, **kwargs):
        raise AssertionError("data-path admission started an OS process")

    monkeypatch.setattr("asyncio.create_subprocess_exec", no_process)
    host_restore_runner.__wrapped__(monkeypatch, tmp_path_factory, request)
    with pytest.raises(BackupValidationError, match="^invalid_backup$"):
        await prepare_backup_restore(io.BytesIO(b"{}"))


async def test_production_restore_still_refuses_without_configured_runner(monkeypatch):
    monkeypatch.delenv("DM_RESTORE_RUNNER_IMAGE", raising=False)
    with pytest.raises(BackupValidationError, match="^runner_unavailable$"):
        await prepare_backup_restore(io.BytesIO(b"{}"))
