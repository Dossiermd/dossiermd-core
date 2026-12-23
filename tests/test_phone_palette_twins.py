"""The phone palettes hold the web's colours, whose contrast web/scripts/check-contrast.mjs gates."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
Hsl = tuple[float, ...]

# Phone token → web token. A `d` prefix on the phone name is the dark theme.
TOKENS = {
    "primary": "primary",
    "primaryFg": "primary-foreground",
    "background": "background",
    "foreground": "foreground",
    "card": "card",
    "muted": "muted",
    "mutedFg": "muted-foreground",
    "accent": "accent",
    "accentFg": "accent-foreground",
    "destructive": "destructive",
    "success": "success",
    "border": "border",
    "ink3": "ink-3",
    "calendarOutside": "calendar-outside",
    **{tone: tone for tone in ("sage", "clay", "ochre", "plum", "steel")},
    **{f"{tone}Tint": f"{tone}-tint" for tone in ("sage", "clay", "ochre", "plum", "steel")},
}
ACCENTS = ("teal", "green", "blue", "violet", "rose", "orange")
# The order of the accent palette's fields in Theme.kt, and (without labels) in Theme.swift.
ACCENT_FIELDS = (
    ("light", "primary"),
    ("dark", "primary"),
    ("light", "accent"),
    ("light", "accent-foreground"),
    ("dark", "accent"),
    ("dark", "accent-foreground"),
    ("dark", "primary-foreground"),
)


def _web() -> dict[str, dict[str, Hsl]]:
    css = re.sub(r"/\*.*?\*/", "", (ROOT / "web/src/index.css").read_text(), flags=re.S)
    css = css.split("@media print")[0]
    blocks: dict[str, dict[str, Hsl]] = {}
    for selector, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
        for name, h, s, lightness in re.findall(
            r"--([\w-]+):\s*([\d.]+) ([\d.]+)% ([\d.]+)%;", body
        ):
            hsl = (float(h), float(s), float(lightness))
            blocks.setdefault(selector.strip(), {})[name] = hsl
    light = blocks[":root"]
    dark = {**light, **blocks[".dark"], **blocks[".dark, .ink-band"]}
    themes = {}
    for accent in ACCENTS:
        themes[f"light {accent}"] = {**light, **blocks.get(f':root[data-accent="{accent}"]', {})}
        themes[f"dark {accent}"] = {**dark, **blocks.get(f'.dark[data-accent="{accent}"]', {})}
    return themes


def _phones() -> dict[str, tuple[str, str, str]]:
    """The source, with every colour as `<h s l>`, and how it opens a token and an accent."""
    kotlin = (ROOT / "android/app/src/main/java/com/dossiermd/ui/theme/Theme.kt").read_text()
    swift = (ROOT / "ios/DossierMD/UI/Theme.swift").read_text()

    def colour(match: re.Match[str]) -> str:
        h, s, lightness = (float(v) for v in match.groups())
        return f"<{h:g} {round(s * 100, 2):g} {round(lightness * 100, 2):g}>"

    return {
        "android": (
            re.sub(r"Color\.hsl\(([\d.]+)f, ([\d.]+)f, ([\d.]+)f\)", colour, kotlin),
            r"\bval {} = ",
            r"Accent\.{} -> AccentColors\((.*?)\n    \)",
        ),
        "ios": (
            re.sub(r"Color\(hsl: ([\d.]+), ([\d.]+), ([\d.]+)\)", colour, swift),
            r"\bstatic let {} = ",
            r"case \.{}: return AccentColors\((.*?)\n    \)",
        ),
    }


def _hsl(text: str) -> Hsl:
    return tuple(float(v) for v in text.split())


def _token(source: str, opening: str, name: str) -> Hsl:
    found = re.findall(opening.format(name) + r"<([^>]+)>", source)
    assert len(found) == 1, f"{opening.format(name)}: {len(found)}"
    return _hsl(found[0])


def test_the_phone_palettes_are_the_webs() -> None:
    web = _web()
    for phone, (source, opening, _) in _phones().items():
        for name, css in TOKENS.items():
            assert _token(source, opening, name) == web["light teal"][css], f"{phone}: {name}"
            dark = "d" + name[0].upper() + name[1:]
            assert _token(source, opening, dark) == web["dark teal"][css], f"{phone}: {dark}"
        assert (
            _token(source, opening, "dDestructiveFg") == web["dark teal"]["destructive-foreground"]
        ), phone


def test_every_accent_is_the_webs() -> None:
    web = _web()
    for phone, (source, _, block) in _phones().items():
        on_primary = web["dark teal"]["primary-foreground"]
        for accent in ACCENTS:
            body = re.search(block.format(accent.upper()), source, flags=re.S)
            assert body, f"{phone}: {accent}"
            colours = [_hsl(c) for c in re.findall(r"<([^>]+)>", body[1])]
            # The last field, dark on-primary, defaults to teal's.
            colours += [on_primary] * (len(ACCENT_FIELDS) - len(colours))
            expected = [web[f"{mode} {accent}"][css] for mode, css in ACCENT_FIELDS]
            assert colours == expected, f"{phone}: {accent}"


def test_ios_filled_buttons_use_the_accents_own_ink() -> None:
    """`.borderedProminent` draws a white label whatever the accent; only the shared style may use it."""
    users = {
        path.name
        for path in (ROOT / "ios/DossierMD").rglob("*.swift")
        if ".buttonStyle(.borderedProminent)" in path.read_text(encoding="utf-8")
    }
    assert users == {"Theme.swift"}
