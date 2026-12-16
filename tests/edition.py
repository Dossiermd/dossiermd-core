"""Which edition the suite runs: the core alone, or the core with the hosted extension.

The public tests never import the hosted package. Hosted cases live in the extension's own test
package, which ``DM_EXTENSION_TESTS`` names. Where a public registry of cases (the crypto write
cases, for example) also covers hosted code, it loads the module that holds those cases by name
from that package, and only when the extension is loaded: the same way the application loads an
extension from ``DM_EXTENSIONS``.
"""

from __future__ import annotations

import importlib
import os
from pathlib import Path
from types import ModuleType

import pytest

from app.extensions import loaded_extensions

# The package of the extension's own test cases, as the extension's test setup names it in
# ``DM_EXTENSION_TESTS``. The public tree names none: the suite then runs the core alone.
EXTENSION_TESTS = os.environ.get("DM_EXTENSION_TESTS", "")


def extension_tests(module: str = "") -> ModuleType:
    """The extension's test package, or its submodule ``module``. ImportError when the suite
    has none, as for any missing module."""
    if not EXTENSION_TESTS:
        raise ImportError("DM_EXTENSION_TESTS names no extension test package")
    return importlib.import_module(f"{EXTENSION_TESTS}.{module}" if module else EXTENSION_TESTS)


try:  # the extension's test package names the extension; the public tree has none
    _package = extension_tests()
    HOSTED_EXTENSION: str = _package.EXTENSION
    HOSTED_SOURCE: str = _package.SOURCE
    HOSTED_IMPORT_ROOT: str = _package.IMPORT_ROOT
    HOSTED_REVIEW_DIR: str = _package.REVIEW_DIR
    # The extension's review snapshots beside its tests, or None in the public tree.
    HOSTED_SNAPSHOTS: Path | None = Path(str(_package.__file__)).parent / "snapshots"
except ImportError:
    HOSTED_EXTENSION = HOSTED_SOURCE = HOSTED_IMPORT_ROOT = HOSTED_REVIEW_DIR = ""
    HOSTED_SNAPSHOTS = None

# Module-name prefixes of the code the source gates follow: the core's, and the extension's
# where the tree has it.
MODULE_PREFIXES = ("app.",) + ((f"{HOSTED_EXTENSION}.",) if HOSTED_EXTENSION else ())


def hosted() -> bool:
    """True when the hosted extension is loaded (the default wherever the tree has it)."""
    return bool(HOSTED_EXTENSION) and any(
        name == HOSTED_EXTENSION for name, _ in loaded_extensions()
    )


def hosted_cases(module: str) -> ModuleType | None:
    """The extension's test module ``module``, or None when the suite runs the core alone."""
    return extension_tests(module) if hosted() else None


HOSTED_ONLY = "needs the hosted extension"
requires_hosted = pytest.mark.skipif(not hosted(), reason=HOSTED_ONLY)
