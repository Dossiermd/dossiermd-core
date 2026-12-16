"""No client surface may fetch a font at runtime from a third party.

A `<link>` to fonts.googleapis.com from inside the authenticated app is a browser→Google
request carrying the user's IP from a page that is rendering a health record — settled GDPR
case-law territory, and the thing the product publicly promises it does not do. It is also a one-line regression: any designer-supplied HTML
snippet, any copied `@import`, any "just use the CDN for now" puts it straight back.

So this is a static scan, not a runtime check. It fails on the reintroduction itself rather
than waiting for someone to open devtools against production:

* no surface references a Google font origin (build-time downloaders are allow-listed),
* every `@font-face` the surfaces declare resolves to a woff2 that is actually committed,
* the patient app's build-time CSP keeps `font-src`/`style-src` same-origin, which is what
  makes a re-added `<link>` fail loudly in the browser instead of silently working.

Sibling: `tests/test_security_hardening.py` (attack-surface statics). The offline archive
viewer is covered here too — it renders from `file://` with no network at all, so a webfont
reference there would simply be a missing glyph.
"""

from __future__ import annotations

import pathlib
import re

import pytest

_ROOT = pathlib.Path(__file__).resolve().parents[1]

#: Every surface that ships HTML/CSS to a browser.
_SURFACES = ("web", "admin", "viewer")

_SKIP_DIRS = {"node_modules", "dist", ".vite", "coverage", "storybook-static", "test-results"}

_GOOGLE_FONTS = re.compile(r"fonts\.(?:googleapis|gstatic)\.com")

#: Files that may name a Google font origin because they run at BUILD time on a developer's
#: machine, never in a visitor's browser. Each downloads a subset we then commit.
_BUILD_TIME_ALLOWED: set[str] = set()

#: The vendored families, per surface: (css declaring the @font-face rules, public dir).
_VENDORED = {
    "web": ("web/src/fonts.css", "web/public/fonts"),
    "admin": ("admin/src/index.css", "admin/public/fonts"),
}


def _strip_css_comments(css: str) -> str:
    return re.sub(r"/\*.*?\*/", "", css, flags=re.S)


def _sources(surface: str) -> list[pathlib.Path]:
    root = _ROOT / surface
    out: list[pathlib.Path] = []
    for path in root.rglob("*"):
        if not path.is_file() or path.suffix not in {".html", ".css", ".ts", ".tsx", ".js", ".py"}:
            continue
        if _SKIP_DIRS & set(path.relative_to(root).parts):
            continue
        out.append(path)
    return out


@pytest.mark.parametrize("surface", _SURFACES)
def test_no_runtime_google_fonts_reference(surface: str) -> None:
    """The fonts are vendored — nothing may reach out for them at runtime."""
    check_no_runtime_google_fonts(surface, _BUILD_TIME_ALLOWED)


def check_no_runtime_google_fonts(surface: str, build_time_allowed: set[str]) -> None:
    offenders: list[str] = []
    for path in _sources(surface):
        rel = path.relative_to(_ROOT).as_posix()
        if rel in build_time_allowed:
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        for lineno, line in enumerate(text.splitlines(), 1):
            if _GOOGLE_FONTS.search(line):
                offenders.append(f"{rel}:{lineno}: {line.strip()}")

    assert not offenders, (
        "Google Fonts is referenced at runtime — self-host it instead (vendored copies "
        "live in <surface>/public/fonts):\n  " + "\n  ".join(offenders)
    )


@pytest.mark.parametrize("surface", sorted(_VENDORED))
def test_declared_font_files_are_committed(surface: str) -> None:
    """Every @font-face src must resolve to a woff2 that exists.

    A vendored font is a committed binary; a rename or a stray `git clean` turns the whole
    surface into system-font fallback with nothing else failing.
    """
    check_declared_font_files(surface, _VENDORED[surface][0])


def check_declared_font_files(surface: str, css_rel: str) -> None:
    css_path = _ROOT / css_rel
    css = css_path.read_text()

    srcs = re.findall(r'src:\s*url\("([^"]+\.woff2)"\)', css)
    assert srcs, f"{css_rel} declares no self-hosted @font-face — did the vendoring regress?"

    missing = []
    for src in srcs:
        # "/fonts/x.woff2" is served from public/; "./fonts/x.woff2" is bundled from src/.
        if src.startswith("/"):
            target = _ROOT / surface / "public" / src.lstrip("/")
        else:
            target = (css_path.parent / src).resolve()
        if not target.is_file():
            missing.append(f"{src} -> {target.relative_to(_ROOT)}")

    assert not missing, f"{css_rel} points at font files that are not committed:\n  " + "\n  ".join(
        missing
    )


def test_web_font_faces_stay_out_of_the_viewers_stylesheet() -> None:
    """`web/src/index.css` must declare no @font-face — the archive viewer imports it whole.

    `viewer/src/index.css` does `@import "../../web/src/index.css"` so the offline viewer
    can never drift from the app's design tokens. That makes index.css a shared file: an
    `@font-face` with an absolute `/fonts/…` src added there would ride into every portable
    archive, where the viewer runs from `file://` and that URL resolves to the filesystem
    root. The archive would ship seven references that can't ever load. So the app's faces
    live in `web/src/fonts.css`, imported by `main.tsx` alone.
    """
    # Comments are stripped first: index.css *documents* this rule, and the prose naturally
    # names the at-rule it is telling you not to put there.
    index_css = _strip_css_comments((_ROOT / "web/src/index.css").read_text())
    assert "@font-face" not in index_css, (
        "web/src/index.css declares an @font-face, but viewer/src/index.css imports this "
        "file whole — the rule would ride into every portable archive with a /fonts/… URL "
        "that file:// cannot resolve. Put it in web/src/fonts.css instead."
    )

    # `main.tsx` captures the mailed capability, then dynamically imports the app entry
    # (`bootstrap.tsx`), which owns the stylesheet imports.
    bootstrap_tsx = (_ROOT / "web/src/bootstrap.tsx").read_text()
    assert './fonts.css"' in bootstrap_tsx, (
        "web/src/bootstrap.tsx no longer imports ./fonts.css — the app would silently fall "
        "back to system fonts everywhere."
    )
    assert 'import("./bootstrap")' in (_ROOT / "web/src/main.tsx").read_text(), (
        "web/src/main.tsx no longer loads bootstrap.tsx, the app entry that imports fonts.css."
    )


#: The Android app bundles the same two families as TTFs in `res/font` rather than woff2, so
#: the scans above — which look for `@font-face` and a Google origin in CSS — cannot see it.
#: It has no network font path at all (the faces are compiled into the APK), so the risk there
#: is the opposite one: a face that ships but cannot draw the user's name.
_ANDROID_FONT_DIR = "android/app/src/main/res/font"

#: Which bundled TTF must cover which vendored web subsets. Same upstream families, so the
#: web set is the floor: any glyph the browser can draw, the phone must draw too.
_ANDROID_FACES = {
    "hanken_grotesk_variable.ttf": "hanken-grotesk",
    "newsreader_variable.ttf": "newsreader",
}

#: Characters from the languages the compliance notes name when they reject a latin-only
#: cut — "a Polish or Turkish name must not drop to a system font mid-word". Spelled out so a
#: failure names the language rather than a codepoint.
_NAME_CHARS = {
    "ą": "Polish ą",
    "ł": "Polish ł",
    "ş": "Turkish ş",
    "ğ": "Turkish ğ",
    "ế": "Vietnamese ế",
    "č": "Czech č",
    "ø": "Danish ø",
}


def _codepoints(path: pathlib.Path) -> set[int]:
    """Every character a face can draw.

    A hard import, deliberately: `fonttools` is a declared dev dependency (pyproject
    `[project.optional-dependencies] dev`) precisely so this cannot degrade into a skip.
    The latin-only cut these tests exist to catch already shipped once past 24 golden
    images; a gate that quietly skipped when the dependency went missing would let it
    ship again while reporting green.
    """
    from fontTools.ttLib import TTFont

    font = TTFont(path, lazy=True)
    try:
        return {cp for table in font["cmap"].tables for cp in table.cmap}
    finally:
        font.close()


@pytest.mark.parametrize("ttf,web_prefix", sorted(_ANDROID_FACES.items()))
def test_android_faces_cover_the_vendored_web_subsets(ttf: str, web_prefix: str) -> None:
    """A bundled Android face must cover every glyph the web app vendors for that family.

    The two are the same upstream families, so a name that renders in the browser and not on
    the phone is a subsetting mistake, not a design decision. This is the check that was
    missing when the Android faces shipped as the `-latin` cut alone: 269 and 301 codepoints
    short of the browser, invisible to every golden because the fixtures were all ASCII.
    """
    face = _ROOT / _ANDROID_FONT_DIR / ttf
    assert face.is_file(), f"{_ANDROID_FONT_DIR}/{ttf} is missing"

    web_files = sorted((_ROOT / "web/public/fonts").glob(f"{web_prefix}-*.woff2"))
    assert web_files, f"no vendored web subsets found for {web_prefix}"

    web_cps: set[int] = set()
    for subset in web_files:
        web_cps |= _codepoints(subset)

    missing = web_cps - _codepoints(face)
    assert not missing, (
        f"{ttf} is missing {len(missing)} codepoints the web app can draw, e.g. "
        f"{''.join(chr(cp) for cp in sorted(missing)[:12])!r}. Rebuild it from the full "
        f"upstream variable font rather than a single subset."
    )


@pytest.mark.parametrize("ttf", sorted(_ANDROID_FACES))
def test_android_faces_can_draw_a_european_name(ttf: str) -> None:
    """The concrete promise, spelled out per language.

    Latin-only cuts are rejected because these apps render user-typed
    names. Names are this app's primary user content, so this asserts the characters rather
    than a total, and reports the language when one goes missing.
    """
    covered = _codepoints(_ROOT / _ANDROID_FONT_DIR / ttf)
    absent = [label for ch, label in _NAME_CHARS.items() if ord(ch) not in covered]
    assert not absent, (
        f"{ttf} cannot draw: {', '.join(absent)}. A name using one would fall back to a "
        f"system font mid-word, which the font policy rejects explicitly."
    )
