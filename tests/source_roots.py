"""The Python source that the source-scanning security gates walk.

The core under ``app/`` and, where the tree has it, the hosted extension: its code opens
family ciphers and writes ciphertext too (the demo seeder), so the same reviewed inventories
must cover it.
"""

from __future__ import annotations

from pathlib import Path

from tests.edition import HOSTED_IMPORT_ROOT, HOSTED_SOURCE

_PACKAGES = (("app", "."),) + (((HOSTED_SOURCE, HOSTED_IMPORT_ROOT),) if HOSTED_SOURCE else ())


def python_sources(root: Path) -> list[tuple[Path, str]]:
    """(file, dotted module name) for every Python file under the scanned packages of ``root``.
    A package's ``__init__`` keeps that last part, as the gates' own module names do."""
    found = []
    for package, import_root in _PACKAGES:
        base = root / package
        if base.is_dir():
            for path in sorted(base.rglob("*.py")):
                parts = path.relative_to(root / import_root).with_suffix("").parts
                found.append((path, ".".join(parts)))
    return found
