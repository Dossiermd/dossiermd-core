"""The public CLI reference (devdocs/docs/reference/cli.md) matches ``app.cli.build_parser``.

Fails when a command or flag exists in the parser but not on the page, when the page lists a
command or flag the parser does not have, when a choice of a flag is missing from its section,
or when a flag table's "Required" column disagrees with the parser. Needs no database.
"""

from __future__ import annotations

import argparse
import re
from dataclasses import dataclass, field
from pathlib import Path
from unittest.mock import patch

from app.cli import build_parser

ROOT = Path(__file__).resolve().parents[1]
PAGE = ROOT / "devdocs" / "docs" / "reference" / "cli.md"

FLAG = re.compile(r"(?<![\w-])--[a-z][a-z0-9-]*")
CELL_SPLIT = re.compile(r"(?<!\\)\|")
HEADING = re.compile(r"^(#{2,3}) (.*)$")


@dataclass
class Section:
    """What the page says about one command."""

    text: str = ""  # everything a flag may be mentioned in
    listed: set[str] = field(default_factory=set)  # flags in usage lines and flag-table cells
    required: dict[str, bool] = field(default_factory=dict)  # from a "Required" column


def _parser_commands() -> dict[str, argparse.ArgumentParser]:
    """Every runnable command, nested ones as ``"secops status"``."""

    def walk(parser: argparse.ArgumentParser, prefix: str) -> dict[str, argparse.ArgumentParser]:
        subs = [a for a in parser._actions if isinstance(a, argparse._SubParsersAction)]
        if not subs:
            return {prefix: parser}
        out: dict[str, argparse.ArgumentParser] = {}
        for name, child in subs[0].choices.items():
            out |= walk(child, f"{prefix} {name}".strip())
        return out

    # The page is the core's reference: an extension's commands are documented with it.
    with patch("app.cli.extension_cli_commands", lambda subparsers: {}):
        parser = build_parser()
    return walk(parser, "")


def _cells(line: str) -> list[str]:
    return [c.strip() for c in CELL_SPLIT.split(line.strip().strip("|"))]


def _page() -> tuple[set[str], dict[str, Section]]:
    """The command index, and each command's section."""
    lines = PAGE.read_text(encoding="utf-8").splitlines()
    index: set[str] = set()
    sections: dict[str, Section] = {}
    group = ""  # current ## heading
    intro: dict[str, list[str]] = {}  # ## heading -> its text before the first ###
    current: str | None = None  # command of the current ### heading
    header: list[str] = []
    in_code = False
    for line in lines:
        if line.startswith("```"):
            in_code = not in_code
            continue
        heading = None if in_code else HEADING.match(line)
        if heading:
            header = []
            if heading.group(1) == "##":
                group, current = heading.group(2), None
                intro[group] = []
            else:
                name = re.fullmatch(r"`([a-z0-9-]+)`", heading.group(2))
                current = name.group(1) if name else None
                if current:
                    sections[current] = Section(text="\n".join(intro.get(group, [])))
            continue
        if current is None:
            intro.setdefault(group, []).append(line)
        else:
            sections[current].text += "\n" + line
        if in_code and current and line.startswith(f"python -m app.cli {current}"):
            sections[current].listed |= set(FLAG.findall(line))
        if not line.startswith("|") or in_code:
            header = [] if not line.startswith("|") else header
            continue
        cells = _cells(line)
        if not header:
            header = cells
            continue
        if set(cells[0]) <= set("-: "):
            continue
        if group == "Command index":
            index |= set(re.findall(r"`([a-z0-9 -]+)`", cells[1]))
        elif header[0] == "Flag" and current:
            flags = FLAG.findall(cells[0])
            sections[current].listed |= set(flags)
            if "Required" in header:
                said = cells[header.index("Required")].lower().startswith("yes")
                for flag in flags:
                    sections[current].required[flag] = said
        elif header[0] in ("Command", "Subcommand"):
            name = re.fullmatch(r"`([a-z0-9-]+)`", cells[0])
            if name:
                command = name.group(1)
                if header[0] == "Subcommand" and group == "Security operations":
                    command = f"secops {command}"
                section = sections.setdefault(command, Section())
                section.text += "\n" + " | ".join(header) + "\n" + line
                for i, title in enumerate(header):
                    if "lag" in title or title.startswith("`--"):
                        section.listed |= set(FLAG.findall(title))
                        if "lag" in title:
                            section.listed |= set(FLAG.findall(cells[i]))
    return index, sections


def _options(parser: argparse.ArgumentParser) -> list[argparse.Action]:
    return [a for a in parser._actions if not isinstance(a, argparse._HelpAction)]


def _long(action: argparse.Action) -> str:
    return next(o for o in action.option_strings if o.startswith("--"))


def test_command_index_matches_the_parser() -> None:
    index, sections = _page()
    commands = set(_parser_commands())
    assert commands - index == set(), f"commands missing from the index: {commands - index}"
    assert index - commands == set(), f"index lists unknown commands: {index - commands}"
    undescribed = sorted(c for c in commands if c not in sections)
    assert not undescribed, f"commands without a section or table row: {undescribed}"
    assert set(sections) <= commands, f"sections for unknown commands: {set(sections) - commands}"


def test_every_flag_is_documented_and_every_documented_flag_exists() -> None:
    _, sections = _page()
    problems = []
    for command, parser in sorted(_parser_commands().items()):
        section = sections.get(command, Section())
        mentioned = set(FLAG.findall(section.text))
        real = set()
        for action in _options(parser):
            if not action.option_strings:
                if action.dest not in section.text:
                    problems.append(f"{command}: positional {action.dest} not documented")
                continue
            flag = _long(action)
            real.add(flag)
            if flag not in mentioned:
                problems.append(f"{command}: {flag} not documented")
        for flag in sorted(section.listed - real):
            problems.append(f"{command}: page lists {flag}, which the parser does not have")
    assert not problems, "\n".join(problems)


def test_choices_are_named_in_each_section() -> None:
    _, sections = _page()
    problems = []
    for command, parser in sorted(_parser_commands().items()):
        text = sections.get(command, Section()).text
        for action in _options(parser):
            if action.choices is None or isinstance(action.choices, range):
                continue
            for choice in action.choices:
                if not re.search(rf"(?<![\w-]){re.escape(str(choice))}(?![\w-])", text):
                    problems.append(f"{command}: {_long(action)} choice {choice!r} not named")
    assert not problems, "\n".join(problems)


def test_required_column_matches_the_parser() -> None:
    _, sections = _page()
    problems = []
    for command, parser in sorted(_parser_commands().items()):
        required = sections.get(command, Section()).required
        for action in _options(parser):
            if action.option_strings and _long(action) in required:
                if required[_long(action)] != action.required:
                    problems.append(
                        f"{command}: {_long(action)} page says required="
                        f"{required[_long(action)]}, parser says {action.required}"
                    )
    assert not problems, "\n".join(problems)
