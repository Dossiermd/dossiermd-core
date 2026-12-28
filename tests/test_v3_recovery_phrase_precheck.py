"""A phrase an app made is not a BIP39 mnemonic, and nothing calls it malformed.

The apps make a family's phrase from their own 64-word list (`web/src/lib/vaultCustody.ts`
`generateRecoveryPhrase24`, and its Android/iOS twins). CLI `restore` once ran the BIP39 checksum
first, so it called the exact phrase shown at sign-up malformed before its unwrap was ever tried.
The in-app "Check your recovery phrase" opens the family's wrap on the device.
"""

from __future__ import annotations

import argparse
import json
import secrets
from typing import Any

import pytest
from sqlalchemy import delete, select

import app.db as _appdb
from app import cli
from app.models.family_key import FamilyKey
from app.models.record import MedicalRecord
from app.models.user import User
from app.security.opaque import b64u_decode, b64u_encode, unwrap_recovery_v4, wrap_recovery_v4
from tests.cli_queue import use_cli_queue
from tests.session_cases import issue_access
from tests.test_tno_backup_key_commitments import _register
from tests.test_tno_outward_reports import TITLE, _member

pytestmark = pytest.mark.asyncio

# The apps' recovery word list (web `RECOVERY_WORDS`, Android/iOS `VaultCustody`).
_WORDS = (
    "anchor autumn beacon birch breeze canyon cedar cipher cobalt coral crystal dawn delta "
    "ember falcon fjord forest glacier granite harbor horizon ivory jasper lantern linen maple "
    "meadow meridian mist nebula obsidian onyx opal orbit osprey pebble phoenix pine quartz "
    "raven ridge river saffron sage sequoia shadow silver solstice sparrow spruce summit "
    "timber topaz tundra velvet vermilion vertex violet voyage willow winter zephyr zenith "
    "zircon"
).split()


def _v3_phrase() -> str:
    return " ".join(_WORDS[b & 63] for b in secrets.token_bytes(24))


async def _family_with_v3_phrase(client: Any, email: str) -> tuple[dict[str, Any], str]:
    reg = await _register(client, email)
    return reg, await _set_phrase(reg)


async def _set_phrase(reg: dict[str, Any]) -> str:
    phrase = _v3_phrase()
    raw = reg["dk_std"] + reg["pv_seed"] + reg["dk_priv"] + reg["pvp_seed"]
    salt, wrapped = wrap_recovery_v4(reg["family_id"], phrase, raw)
    async with _appdb.SessionLocal() as session:
        row = await session.scalar(select(FamilyKey).where(FamilyKey.family_id == reg["family_id"]))
        assert row is not None
        row.recovery_wrapped_dek, row.recovery_salt = wrapped, salt
        await session.commit()
    return phrase


async def test_the_in_app_check_runs_on_the_device(client):
    """The phrase never reaches the server: the app reads the wrap and opens it itself."""
    reg, phrase = await _family_with_v3_phrase(client, "v3-phrase-verify@example.com")
    token = await issue_access(reg["user_id"])
    headers = {"Authorization": f"Bearer {token}"}

    served = await client.get(f"/units/{reg['family_id']}/recovery-phrase/wrap", headers=headers)
    assert served.status_code == 200, served.text
    wrapped = b64u_decode(served.json()["recovery_wrapped"])
    raw = reg["dk_std"] + reg["pv_seed"] + reg["dk_priv"] + reg["pvp_seed"]
    assert unwrap_recovery_v4(reg["family_id"], phrase, wrapped) == raw
    # The published vault key comes with it, so the app can tell a stale wrap from the live one.
    async with _appdb.SessionLocal() as session:
        row = await session.scalar(select(FamilyKey).where(FamilyKey.family_id == reg["family_id"]))
        assert row is not None and row.pub_vault
        assert served.json()["pub_vault"] == b64u_encode(row.pub_vault)


def _fake_prepare(monkeypatch) -> None:
    """Stand in for the restore runner's admission, which this test setup has no runner
    for."""
    import contextlib
    from types import SimpleNamespace

    import app.backup.runner as runner

    prepared = SimpleNamespace(backup=SimpleNamespace(), blobs={})

    async def prepare(_fh):  # type: ignore[no-untyped-def]
        return contextlib.nullcontext(prepared)

    monkeypatch.setattr(runner, "prepare_backup_restore", prepare)


async def _cli_restore(tmp_path, phrase: str) -> None:
    path = tmp_path / "backup.zip"
    path.write_bytes(b"admitted by the stand-in runner")
    await cli._restore(argparse.Namespace(**{"in": str(path), "recovery_code": phrase}))


# The restore fence of this test setup refuses: exit 1, never the exit 2 of a malformed phrase.


async def test_cli_restore_does_not_refuse_a_v3_phrase_as_bip39(tmp_path, capsys, monkeypatch):
    _fake_prepare(monkeypatch)
    with pytest.raises(SystemExit) as exc:
        await _cli_restore(tmp_path, _v3_phrase())
    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "BIP39" not in err and "recovery phrase" not in err


@pytest.mark.parametrize(
    ("command", "to"),
    [("import-archive", "import an archive"), ("reindex", "rebuild the search index")],
)
async def test_cli_says_when_a_command_needs_the_recovery_phrase(
    client, tmp_path, capsys, monkeypatch, command, to
):
    """The server keeps no family's key. `import-archive` once died deep in the import with
    "503: key service temporarily unavailable"; it asks for the phrase before reading the file."""
    monkeypatch.setattr(cli, "SessionLocal", _appdb.SessionLocal)
    reg = await _register(client, f"v3-{command}@example.com")
    line = [command, "--family", str(reg["family_id"])]
    if command == "import-archive":
        line += ["--in", str(tmp_path / "never-read.zip")]
        use_cli_queue(monkeypatch)
    run = {"import-archive": cli._import_archive, "reindex": cli._reindex}[command]
    capsys.readouterr()
    with pytest.raises(SystemExit) as exc:
        await run(cli.build_parser().parse_args(line))
    assert exc.value.code == 2
    assert capsys.readouterr().err == (
        f"error: --recovery-code is required to {to}: the server does not keep the family's key.\n"
    )


async def test_cli_archive_import_and_reindex_run_with_the_recovery_phrase(
    client, tmp_path, capsys, monkeypatch
):
    monkeypatch.setattr(cli, "SessionLocal", _appdb.SessionLocal)
    keyed, _ = await _member(client, "v3-phrase-import")
    phrase = await _set_phrase(keyed.reg)
    async with _appdb.SessionLocal() as session:
        email = await session.scalar(select(User.email).where(User.id == keyed.reg["user_id"]))
    path = str(tmp_path / "archive.zip")
    use_cli_queue(monkeypatch)

    async def run(command, *line):
        capsys.readouterr()
        await command(
            cli.build_parser().parse_args(
                [line[0], "--family", str(keyed.fid), "--recovery-code", phrase, *line[1:]]
            )
        )
        return capsys.readouterr().out

    await run(cli._archive, "archive", "--out", path)
    async with _appdb.SessionLocal() as session:
        await session.execute(delete(MedicalRecord).where(MedicalRecord.family_id == keyed.fid))
        await session.commit()
    imported = json.loads(
        await run(cli._import_archive, "import-archive", "--in", path, "--actor-email", email)
    )
    assert imported["records"] == 1
    assert TITLE in await run(cli._export, "export", "--format", "json")
    assert json.loads(await run(cli._reindex, "reindex", "--full"))["chunks"] >= 1
