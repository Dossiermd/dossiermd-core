"""iOS <-> backend import-format drift guard.

The regression this whole feature exists to fix: a client shipping 4 of the backend's 7
health-import parsers, twice, with nothing failing in CI. `web/src/pages/ImportDataPage.test.tsx`
(lines ~164-181) and Android's `TwinLogicTest.the_android_import_formats_match_the_backend_importer_registry`
both guard against it by reading `app/services/health_import.py`'s `IMPORTERS` registry off disk
at test time and comparing it to the client's own format list - NEVER a hand-typed copy of the
seven keys living in the test. iOS has no test runner in this environment (no Swift toolchain, and
CI's `ios-build.yml` only runs `xcodebuild build`, never `xcodebuild test` - see
`ios/DossierMDTests/ImportRunsTests.swift`'s docstring), so this pytest is the only thing that
can catch iOS's `IMPORT_FORMATS` drifting from the backend registry.

Both sides carry the BACKEND's registry order (`csv` first) - unlike the web picker, which
deliberately leads with Apple Health for discoverability. So this guard checks list equality
(order included), the same assertion Android's twin makes.

Every failure mode below fails LOUDLY with the path it looked for. It must never skip and never
silently pass on an empty parse - an empty list trivially equals another empty list, which is
exactly how a guard like this rots into a no-op.
"""

import re
from pathlib import Path

_REPO = Path(__file__).resolve().parents[1]
_BACKEND_FILE = _REPO / "app/services/health_import.py"
_IOS_FILE = _REPO / "ios/DossierMD/Screens/ImportSection.swift"


def _backend_importer_keys() -> list[str]:
    """The registry order, parsed from the `IMPORTERS` dict `health_import.py` actually ships."""
    if not _BACKEND_FILE.exists():
        raise AssertionError(f"backend registry not found at {_BACKEND_FILE}")
    source = _BACKEND_FILE.read_text()
    block = re.search(r"^IMPORTERS[^\n]*=\s*\{\n([\s\S]*?)^\}", source, re.MULTILINE)
    if block is None:
        raise AssertionError(f"IMPORTERS dict not found in {_BACKEND_FILE} - regex is stale")
    keys = re.findall(r'^\s*"([a-z_]+)":', block.group(1), re.MULTILINE)
    if not keys:
        raise AssertionError(f"parsed zero importer keys from {_BACKEND_FILE} - regex is stale")
    return keys


def _ios_import_format_keys() -> list[str]:
    """The registry order, parsed from iOS's `IMPORT_FORMATS` literal in `ImportSection.swift`."""
    if not _IOS_FILE.exists():
        raise AssertionError(f"iOS import-format registry not found at {_IOS_FILE}")
    source = _IOS_FILE.read_text()
    block = re.search(r"^let IMPORT_FORMATS:[^\n]*=\s*\[\n([\s\S]*?)^\]", source, re.MULTILINE)
    if block is None:
        raise AssertionError(f"IMPORT_FORMATS literal not found in {_IOS_FILE} - regex is stale")
    keys = re.findall(r'\(\s*"([a-z_]+)"', block.group(1))
    if not keys:
        raise AssertionError(
            f"parsed zero iOS import-format keys from {_IOS_FILE} - regex is stale"
        )
    return keys


def test_ios_import_formats_match_the_backend_importer_registry():
    backend_keys = _backend_importer_keys()
    ios_keys = _ios_import_format_keys()

    assert len(backend_keys) == 7, f"expected 7 backend importers, parsed {backend_keys}"
    # Order-preserving equality: iOS (like Android) mirrors the backend's own registry order,
    # not the web page's discoverability-driven order.
    assert ios_keys == backend_keys, (
        f"iOS IMPORT_FORMATS ({ios_keys}) drifted from the backend IMPORTERS registry "
        f"({backend_keys}) - iOS must offer exactly the parsers the server ships, in the "
        f"server's own order"
    )
