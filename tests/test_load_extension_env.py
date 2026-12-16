"""scripts/load_extension_env.py: a CI job learns its extension tree from a parsed file."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts import load_extension_env as loader


def _tree(tmp_path: Path, text: str, directory: str = "ext") -> Path:
    (tmp_path / directory).mkdir()
    (tmp_path / directory / "extension.env").write_text(text)
    return tmp_path


def test_no_extension_tree_writes_every_key_empty(tmp_path):
    assert loader.load(tmp_path) == {key: "" for key in loader.KEYS}


def test_the_file_sets_only_its_keys(tmp_path):
    root = _tree(tmp_path, "# comment\n\nDM_EXTENSIONS=pkg_one,pkg_two\nDM_EXTENSION_DIR=ext\n")
    values = loader.load(root)
    assert values["DM_EXTENSIONS"] == "pkg_one,pkg_two"
    assert values["DM_EXTENSION_DIR"] == "ext"
    assert values["DM_CLIENT_EXTENSION"] == ""


@pytest.mark.parametrize(
    "line",
    [
        "PATH=/tmp",  # not an allowed key
        "export DM_EXTENSIONS=pkg",  # shell syntax is not parsed
        "DM_EXTENSIONS=pkg; rm -rf /",
        "DM_EXTENSIONS=$(id)",
        "DM_EXTENSION_DIR=../elsewhere",
        "DM_EXTENSION_CI_PATHS=notes/|../x",
        "DM_EXTENSION_CI_PATHS=notes/ more/",
        "DM_EXTENSIONS",
    ],
)
def test_anything_but_an_allowed_key_and_a_plain_value_fails(tmp_path, line):
    with pytest.raises(loader.ExtensionEnvError):
        loader.load(_tree(tmp_path, line + "\n"))


def test_a_key_set_twice_fails(tmp_path):
    with pytest.raises(loader.ExtensionEnvError):
        loader.load(_tree(tmp_path, "DM_EXTENSIONS=a\nDM_EXTENSIONS=b\n"))


def test_the_directory_must_be_the_one_holding_the_file(tmp_path):
    with pytest.raises(loader.ExtensionEnvError):
        loader.load(_tree(tmp_path, "DM_EXTENSION_DIR=other\n"))


def test_two_extension_trees_fail(tmp_path):
    _tree(tmp_path, "", "one")
    _tree(tmp_path, "", "two")
    with pytest.raises(loader.ExtensionEnvError):
        loader.load(tmp_path)


def test_only_a_top_level_file_counts(tmp_path):
    (tmp_path / "a" / "b").mkdir(parents=True)
    (tmp_path / "a" / "b" / "extension.env").write_text("DM_EXTENSIONS=pkg\n")
    assert loader.load(tmp_path)["DM_EXTENSIONS"] == ""


def test_main_appends_to_the_job_environment(tmp_path, monkeypatch):
    env = tmp_path / "github_env"
    env.write_text("EARLIER=1\n")
    monkeypatch.setenv("GITHUB_ENV", str(env))
    monkeypatch.setattr(loader, "ROOT", tmp_path / "missing")
    assert loader.main([]) == 0
    lines = env.read_text().splitlines()
    assert lines[0] == "EARLIER=1"
    assert lines[1:] == [f"{key}=" for key in loader.KEYS]


def test_get_prints_one_value(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(
        loader, "ROOT", _tree(tmp_path, "DM_EXTENSIONS=pkg\nDM_EXTENSION_DIR=ext\n")
    )
    assert loader.main(["--get", "DM_EXTENSIONS"]) == 0
    assert capsys.readouterr().out == "pkg\n"
    assert loader.main(["--get", "PATH"]) == 2
