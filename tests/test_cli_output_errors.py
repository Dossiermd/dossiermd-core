"""An operator command that cannot write its --out file stops with one plain line.

Inside the api and worker containers everything but /tmp is read-only, so a relative
``--out`` used to end in a raw OSError traceback.
"""

import io

import pytest

from app import cli


def test_export_to_an_unwritable_path_prints_one_line(tmp_path, capsys):
    out = tmp_path / "no-such-dir" / "export.json"
    with pytest.raises(SystemExit) as exc:
        cli._emit({"ok": True}, str(out))
    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert err == f"error: cannot write {out}: No such file or directory\n"


def test_backup_to_an_unwritable_path_prints_one_line_and_closes_the_spool(tmp_path, capsys):
    out = tmp_path / "no-such-dir" / "backup.zip"
    spool = io.BytesIO(b"zip bytes")
    with pytest.raises(SystemExit) as exc:
        cli._write_spool(spool, str(out))
    assert exc.value.code == 1
    assert spool.closed
    assert capsys.readouterr().err == f"error: cannot write {out}: No such file or directory\n"


def test_writable_paths_still_write(tmp_path):
    out = tmp_path / "backup.zip"
    assert cli._write_spool(io.BytesIO(b"zip bytes"), str(out)) == 9
    assert out.read_bytes() == b"zip bytes"
