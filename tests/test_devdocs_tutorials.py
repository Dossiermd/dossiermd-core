"""Static checks of the commands and paths in the public tutorials (devdocs/docs/tutorials/).

Nothing here runs a tutorial. It checks that what a tutorial tells the reader to type still
fits the repository: every ``python -m app.cli`` line parses with the real parser, every
Docker Compose service exists, every npm script, test file, ``cd`` target and named repo path
exists, a ``psql`` query names real tables and columns, and an expected ``path:line:text``
output line still matches its file. A command whose program is not classified below fails the
test, so a new kind of step has to be thought about rather than skipped. Needs no database.
"""

from __future__ import annotations

import contextlib
import io
import json
import re
import shlex
from pathlib import Path

import pytest
import yaml

import app.models  # noqa: F401  (fills the metadata)
from app.cli import build_parser
from app.models.base import Base

ROOT = Path(__file__).resolve().parents[1]
TUTORIALS = sorted((ROOT / "devdocs" / "docs" / "tutorials").glob("*.md*"))
# Named so that scripts/select_backend_tests.py selects this file when one of them changes.
TUTORIAL_NAMES = {
    "first-api-call.mdx",
    "first-backup-and-restore.md",
    "first-contribution.md",
    "run-locally.md",
    "verify-the-security-claims.md",
}
COMPOSE = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
SERVICES = set(COMPOSE["services"])

# Programs whose lines need no repository check: they act on the reader's own clone, account
# or machine (git history, GitHub, a text search, a runtime version, a random secret).
UNCHECKED = {"grep", "node", "gh", "python3", "rm", "cat", "sh"}
# Also unchecked: requests to the reader's running installation, shell variables, and a digest
# of the reader's own token.
UNCHECKED |= {"curl", "export", "printf", "sha256sum"}
UNCHECKED_GIT = {"clone", "switch", "diff", "commit", "push"}
PLACEHOLDER = re.compile(r"<[A-Za-z][\w.-]*>")
DUMMY = "00000000-0000-0000-0000-000000000000"
SEPARATORS = {"|", "||", "&&", ";"}
REPO_PATH = re.compile(r"`([\w.-]+(?:/[\w.@-]+)+/?)`")
OUTPUT_LINE = re.compile(r"^([\w./-]+\.\w+):\d+:\s*(.+)$")


def _blocks(text: str, language: str) -> list[str]:
    return re.findall(rf"^[ \t]*```{language}\n(.*?)^[ \t]*```", text, re.M | re.S)


def _commands(block: str) -> list[list[str]]:
    """Each shell command of a block as tokens, with pipes, chains and redirections split."""
    joined = re.sub(r"\\\n\s*", " ", block)
    out: list[list[str]] = []
    for line in joined.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        lexer = shlex.shlex(PLACEHOLDER.sub(DUMMY, line), posix=True, punctuation_chars="|&;<>")
        lexer.whitespace_split = True
        current: list[str] = []
        skip_next = False
        for token in lexer:
            if skip_next:
                skip_next = False
            elif token in SEPARATORS:
                out.append(current)
                current = []
            elif token in ("<", ">", ">>"):
                skip_next = True  # the reader's own local file
            else:
                current.append(token)
        out.append(current)
    return [c for c in out if c]


def _compose_service(args: list[str]) -> str | None:
    """The service a ``docker compose`` subcommand names, and its command after it."""
    sub, rest = args[0], args[1:]
    if sub not in ("exec", "logs", "up", "run", "restart", "stop", "start", "cp"):
        return None
    skip = False
    for token in rest:
        if skip:
            skip = False  # the value of `-e NAME=value`, not the service
        elif token in ("-e", "--env"):
            skip = True
        elif not token.startswith("-"):
            return token
    return None


def _check_cli(argv: list[str], where: str) -> list[str]:
    try:
        with contextlib.redirect_stderr(io.StringIO()):
            build_parser().parse_args(argv)
    except SystemExit:
        return [f"{where}: `python -m app.cli {' '.join(argv)}` does not parse"]
    return []


SQL_WORDS = {
    "as",
    "from",
    "for",
    "distinct",
    "count",
    "length",
    "encode",
    "substring",
    "is",
    "not",
    "null",
}


def _check_sql(sql: str, where: str) -> list[str]:
    """Every table after FROM/JOIN exists, and every column in the select list is in one of them."""
    match = re.match(r"\s*SELECT\s+(.+?)\s+FROM\s+[a-z_]\w*\b(?!\s+for\b)", sql, re.I | re.S)
    if not match:
        return [f"{where}: unrecognised SQL {sql!r}"]
    names = re.findall(r"\b(?:FROM|JOIN)\s+([a-z_]\w*)", sql[match.end(1) :], re.I)
    missing = [name for name in names if name not in Base.metadata.tables]
    if missing:
        return [f"{where}: no table {name}" for name in missing]
    known = {column.name for name in names for column in Base.metadata.tables[name].c}
    select = re.sub(r"'[^']*'|\bAS\s+\w+", " ", match.group(1), flags=re.I)
    columns = {
        token.rsplit(".", 1)[-1]
        for token in re.findall(r"[A-Za-z_][\w.]*(?!\w|\s*\()", select)
        if token.lower() not in SQL_WORDS
    }
    return [f"{where}: no column {c} in {', '.join(names)}" for c in sorted(columns - known)]


def _package_scripts(folder: Path) -> dict[str, str]:
    return json.loads((folder / "package.json").read_text(encoding="utf-8")).get("scripts", {})


def _check(cmd: list[str], cwd: Path, where: str) -> tuple[list[str], Path]:
    program, args = cmd[0], cmd[1:]
    problems: list[str] = []
    if program == "cd":
        if args == ["dossiermd"] and cwd == ROOT:
            return [], ROOT  # the folder `git clone` just made
        target = (cwd / args[0]).resolve()
        if not target.is_dir() or not target.is_relative_to(ROOT):
            problems.append(f"{where}: cd {args[0]}: no such folder")
            return problems, cwd
        return problems, target
    if program == "docker" and args[:1] == ["compose"]:
        service = _compose_service(args[1:])
        if service is not None and service not in SERVICES:
            problems.append(f"{where}: no Compose service {service!r}")
        if service is not None and service in args:
            inner = args[args.index(service) + 1 :]
            if inner[:3] == ["python", "-m", "app.cli"]:
                problems += _check_cli(inner[3:], where)
            elif inner[:1] == ["psql"]:
                env = COMPOSE["services"][service].get("environment", {})
                user = inner[inner.index("-U") + 1]
                db = inner[inner.index("-d") + 1]
                if (user, db) != (env.get("POSTGRES_USER"), env.get("POSTGRES_DB")):
                    problems.append(f"{where}: psql user/database {user}/{db} not the Compose ones")
                problems += _check_sql(inner[inner.index("-c") + 1], where)
        return problems, cwd
    if program == "python" and args[:2] == ["-m", "app.cli"]:
        return _check_cli(args[2:], where), cwd
    if program == "npm":
        folder = cwd
        if args[:1] == ["--prefix"]:
            folder, args = cwd / args[1], args[2:]
        if args[:1] == ["ci"] and not (folder / "package-lock.json").is_file():
            problems.append(f"{where}: no package-lock.json in {folder.relative_to(ROOT)}")
        if args[:1] == ["run"] and args[1] not in _package_scripts(folder):
            problems.append(f"{where}: no npm script {args[1]!r} in {folder.relative_to(ROOT)}")
        return problems, cwd
    if program in ("pytest", "npx"):
        paths = [a for a in args if "/" in a and not a.startswith("-")]
        problems += [f"{where}: no file {p}" for p in paths if not (cwd / p).exists()]
        return problems, cwd
    if program == "./gradlew":
        if not (cwd / "gradlew").is_file():
            problems.append(f"{where}: no gradlew in {cwd.relative_to(ROOT)}")
        for i, token in enumerate(args):
            if token == "--tests":
                name = args[i + 1].rsplit(".", 1)[-1]
                if not list(cwd.glob(f"*/src/test*/**/{name}.kt")):
                    problems.append(f"{where}: no test class {args[i + 1]}")
        return problems, cwd
    if program == "cp":
        if not (cwd / args[0]).exists():
            problems.append(f"{where}: cp {args[0]}: no such file")
        return problems, cwd
    if program == "git":
        if args[:2] == ["config", "core.hooksPath"]:
            if not (cwd / args[2]).is_dir():
                problems.append(f"{where}: no hooks folder {args[2]}")
        elif args[:1] in (["add"], ["status"]):
            paths = [a for a in args[1:] if not a.startswith("-")]
            problems += [f"{where}: no path {p}" for p in paths if not (cwd / p).exists()]
        elif args[:1] and args[0] not in UNCHECKED_GIT:
            problems.append(f"{where}: unclassified git command {args[0]!r}")
        return problems, cwd
    if program in UNCHECKED:
        return problems, cwd
    if program == "docker" and args[:1] in (["network"], ["inspect"], ["run"]):
        return problems, cwd  # the reader's own Docker networks and containers
    return [f"{where}: unclassified command {program!r}; add a check or list it as unchecked"], cwd


@pytest.mark.parametrize("tutorial", TUTORIALS, ids=lambda p: p.name)
def test_tutorial_commands_fit_the_repository(tutorial: Path) -> None:
    problems: list[str] = []
    cwd = ROOT
    for n, block in enumerate(_blocks(tutorial.read_text(encoding="utf-8"), "bash"), 1):
        for cmd in _commands(block):
            found, cwd = _check(cmd, cwd, f"{tutorial.name} bash block {n}")
            problems += found
    assert not problems, "\n".join(problems)


@pytest.mark.parametrize("tutorial", TUTORIALS, ids=lambda p: p.name)
def test_tutorial_paths_and_expected_output_exist(tutorial: Path) -> None:
    text = tutorial.read_text(encoding="utf-8")
    top = {p.name for p in ROOT.iterdir()}
    problems = [
        f"{tutorial.name}: no path {path}"
        for path in REPO_PATH.findall(text)
        if path.split("/")[0] in top and not (ROOT / path).exists()
    ]
    for block in _blocks(text, "text"):
        for line in block.splitlines():
            match = OUTPUT_LINE.match(line.strip())
            if not match:
                continue
            path, content = match.groups()
            target = ROOT / path
            if not target.is_file():
                problems.append(f"{tutorial.name}: expected output names missing file {path}")
            elif content.strip() not in target.read_text(encoding="utf-8"):
                problems.append(f"{tutorial.name}: {path} no longer contains {content.strip()!r}")
    names = set(re.findall(r"`(DM_[A-Z0-9_]+)=", text))
    example = set(re.findall(r"^(DM_[A-Z0-9_]+)=", (ROOT / ".env.example").read_text(), re.M))
    problems += [f"{tutorial.name}: {n} is not in .env.example" for n in sorted(names - example)]
    assert not problems, "\n".join(problems)


def test_every_tutorial_is_named_here():
    assert {path.name for path in TUTORIALS} == TUTORIAL_NAMES
