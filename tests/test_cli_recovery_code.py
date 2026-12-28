"""The CLI reads the recovery phrase from stdin, a file or a prompt, not only from argv."""

from __future__ import annotations

import io

import pytest

from app import cli
from app.security.opaque import normalize_recovery_key

PHRASE = "abandon " * 23 + "art"


def test_dash_reads_the_phrase_from_stdin(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(PHRASE + "\n"))
    assert cli.resolve_recovery_code("-", prompt=False) == PHRASE


def test_at_reads_the_phrase_from_a_file(tmp_path) -> None:
    path = tmp_path / "phrase.txt"
    path.write_text(PHRASE + "\n", encoding="utf-8")
    read = cli.resolve_recovery_code(f"@{path}", prompt=False)
    assert read is not None and normalize_recovery_key(read) == PHRASE


def test_a_literal_phrase_still_works() -> None:
    assert cli.resolve_recovery_code(PHRASE, prompt=False) == PHRASE


def test_restore_without_a_phrase_and_no_terminal_exits_2(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    with pytest.raises(SystemExit) as exc:
        cli.main(["restore", "--in", "missing.zip"])
    assert exc.value.code == 2
    assert "recovery phrase" in capsys.readouterr().err


def test_a_phrase_file_saved_with_a_byte_order_mark_is_accepted(tmp_path) -> None:
    path = tmp_path / "phrase.txt"
    path.write_text("\ufeff" + PHRASE + "\r\n", encoding="utf-8")
    read = cli.resolve_recovery_code(f"@{path}", prompt=False)
    assert read is not None and normalize_recovery_key(read) == PHRASE
