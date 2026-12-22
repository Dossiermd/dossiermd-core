"""A tno_v3 family's recovery phrase is not a BIP39 mnemonic, and the pre-checks accept it.

The apps make a zero-standing-key family's phrase from their own 64-word list
(`web/src/lib/vaultCustody.ts` `generateRecoveryPhrase24`, and its Android/iOS twins). CLI
`restore` ran the BIP39 checksum first, so it called the exact phrase shown at sign-up malformed
before its unwrap was ever tried. The BIP39 check now applies only to a legacy family or backup.
The in-app "Check your recovery phrase" opens such a family's wrap on the device.
"""

from __future__ import annotations

import argparse
import secrets
from typing import Any

import pytest
from sqlalchemy import select

import app.db as _appdb
from app import cli
from app.models.family_key import FamilyKey
from app.security.opaque import b64u_decode, b64u_encode, unwrap_recovery_v4, wrap_recovery_v4
from app.security.recovery import generate_recovery_code
from app.security.tokens import create_token
from tests.test_tno_backup_key_commitments import _register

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
    phrase = _v3_phrase()
    raw = reg["dk_std"] + reg["pv_seed"] + reg["dk_priv"] + reg["pvp_seed"]
    salt, wrapped = wrap_recovery_v4(reg["family_id"], phrase, raw)
    async with _appdb.SessionLocal() as session:
        row = await session.scalar(select(FamilyKey).where(FamilyKey.family_id == reg["family_id"]))
        assert row is not None
        row.recovery_wrapped_dek, row.recovery_salt = wrapped, salt
        await session.commit()
    return reg, phrase


async def test_the_in_app_check_runs_on_the_device(client, monkeypatch):
    """A tno_v3 family's phrase never reaches the server: the app reads the wrap and opens it
    itself, and the server's check refuses such a family without running a KDF."""
    reg, phrase = await _family_with_v3_phrase(client, "v3-phrase-verify@example.com")
    token = create_token(str(reg["user_id"]), "access", token_version=0)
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

    import app.security.opaque as opaque
    import app.security.recovery as recovery

    def no_kdf(*_args, **_kwargs):  # type: ignore[no-untyped-def]
        raise AssertionError("the server ran a KDF over a tno_v3 phrase")

    monkeypatch.setattr(opaque, "unwrap_recovery_v4", no_kdf)
    monkeypatch.setattr(recovery, "unwrap_dek_async", no_kdf)
    refused = await client.post(
        f"/units/{reg['family_id']}/recovery-phrase/verify",
        json={"phrase": phrase},
        headers=headers,
    )
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"]["code"] == "check_on_device"


def _fake_prepare(monkeypatch, *, tno: bool) -> None:
    """Stand in for the restore runner's admission, which this test setup has no runner
    for: the phrase check sits right after it, and needs only the backup's custody."""
    import contextlib
    from types import SimpleNamespace

    import app.backup.runner as runner

    prepared = SimpleNamespace(
        backup=SimpleNamespace(tno_key_metadata={"key_epoch": 1} if tno else None), blobs={}
    )

    async def prepare(_fh):  # type: ignore[no-untyped-def]
        return contextlib.nullcontext(prepared)

    monkeypatch.setattr(runner, "prepare_backup_restore", prepare)


async def _cli_restore(tmp_path, phrase: str) -> None:
    path = tmp_path / "backup.zip"
    path.write_bytes(b"admitted by the stand-in runner")
    await cli._restore(argparse.Namespace(**{"in": str(path), "recovery_code": phrase}))


# Past the phrase check, the restore fence of this test setup refuses: exit 1, not 2.


async def test_cli_restore_does_not_refuse_a_v3_phrase_as_bip39(tmp_path, capsys, monkeypatch):
    _fake_prepare(monkeypatch, tno=True)
    with pytest.raises(SystemExit) as exc:
        await _cli_restore(tmp_path, _v3_phrase())
    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "BIP39" not in err and "recovery phrase" not in err


async def test_cli_restore_still_checks_a_legacy_phrase(tmp_path, capsys, monkeypatch):
    _fake_prepare(monkeypatch, tno=False)
    with pytest.raises(SystemExit) as exc:
        await _cli_restore(tmp_path, _v3_phrase())
    assert exc.value.code == 2
    assert "BIP39 checksum failed" in capsys.readouterr().err

    with pytest.raises(SystemExit) as exc:
        await _cli_restore(tmp_path, generate_recovery_code())
    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "BIP39" not in err and "recovery phrase" not in err


async def test_cli_import_archive_says_a_tno_v3_family_cannot_be_written(
    client, tmp_path, capsys, monkeypatch
):
    """The server holds no key for a tno_v3 family. `import-archive` died deep in the import
    with a traceback ending "503: key service temporarily unavailable", which sends an
    operator to debug the wrong thing; it now says what to do, before reading the file."""
    monkeypatch.setattr(cli, "SessionLocal", _appdb.SessionLocal)
    reg = await _register(client, "v3-import-archive@example.com")
    with pytest.raises(SystemExit) as exc:
        await cli._import_archive(
            argparse.Namespace(
                family=str(reg["family_id"]),
                actor_email=None,
                **{"in": str(tmp_path / "never-read.zip")},
            )
        )
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "keeps no server key" in err and "Your data" in err
