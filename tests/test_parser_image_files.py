"""The parser image copies a fixed list of files, so a new import has to be added to it."""

from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _repo_modules(path: Path) -> set[str]:
    """The files of this repository that a module imports, inside functions too."""
    found = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        names = []
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            names = [node.module, *(f"{node.module}.{alias.name}" for alias in node.names)]
        for name in names:
            file = f"{name.replace('.', '/')}.py"
            if name.startswith(("app.", "parser_runner.")) and (ROOT / file).is_file():
                found.add(file)
    return found


def test_the_parser_image_has_every_module_its_code_imports() -> None:
    dockerfile = (ROOT / "deploy/parser-runner/Dockerfile").read_text(encoding="utf-8")
    runtime = dockerfile.split(" AS runtime\n")[1].split("\nFROM ")[0]
    copied = set(
        re.findall(
            r"(?:app|parser_runner)/[\w/]+\.py",
            "\n".join(line for line in runtime.splitlines() if line.startswith("COPY ")),
        )
    )
    assert "app/services/extract.py" in copied
    missing = {file: gone for file in copied if (gone := _repo_modules(ROOT / file) - copied)}
    assert missing == {}
