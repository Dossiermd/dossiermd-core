"""iOS `retainsCreateSubmit` callers label their `onShow:` closure.

`retainsCreateSubmit(owner:row:onShow:onAppearRestored:)` has two trailing function parameters. In
Swift 5 mode an unlabelled trailing closure binds to the LAST one, `onAppearRestored`, which runs
only when the form appears with a held attempt and never on an owner change. A caller written as
`.retainsCreateSubmit(owner: x) { _ in reset() }` therefore compiles and silently skips its
reset on a person switch (one that reads the snapshot as optional fails to compile instead). This
source scan runs without a Swift toolchain and keeps every caller explicit.
"""

import re
from pathlib import Path

_IOS = Path(__file__).resolve().parents[1] / "ios"
_TRAILING = re.compile(r"\.retainsCreateSubmit\([^\n]*\)\s*\{")


def test_retains_create_submit_never_takes_a_trailing_closure() -> None:
    sources = sorted(_IOS.rglob("*.swift"))
    assert sources, f"no Swift sources under {_IOS}"
    offenders = [
        f"{path.relative_to(_IOS)}:{text.count(chr(10), 0, match.start()) + 1}"
        for path in sources
        for text in [path.read_text()]
        for match in _TRAILING.finditer(text)
    ]
    assert not offenders, "label the closure `onShow:` (see the docstring): " + ", ".join(offenders)
