"""Build the design kit and installed platform icons from one vector mark.

Requires fontTools + Pillow (the existing Python dev extras) and web's locked
Node dependencies. Run from any directory: python scripts/build_brand.py.
"""

from __future__ import annotations

import json
import math
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import quote
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.ttLib import TTFont
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
BRAND = ROOT / "brand"
COLORS = json.loads((BRAND / "tokens.json").read_text())["colors"]
FONT_DIR = ROOT / "android/app/src/main/res/font"
UI = TTFont(FONT_DIR / "hanken_grotesk_variable.ttf")
DISPLAY = TTFont(FONT_DIR / "newsreader_variable.ttf")
RASTERS: list[dict] = []


def load_paths(name: str) -> list[dict]:
    # nosemgrep: use-defused-xml-parse -- parses tracked brand artwork only
    root = ET.parse(BRAND / "source" / name).getroot()  # noqa: S314 — trusted, tracked artwork
    return [element.attrib for element in root if element.tag.endswith("path")]


PATHS = load_paths("mark.svg")
# Purpose-made for 24 px and below: same silhouette, thicker bowl horizontals.
SMALL_PATHS = load_paths("mark-small.svg")
# The boxed D, the logo in every header: the mark BOX_MARK_HEIGHT tall, centred in a rounded
# square with corners of BOX_RADIUS, both on the box's 100 grid.
BOX_RADIUS = 29
BOX_MARK_HEIGHT = 53
# A D drawn shorter than this, in px/dp/pt, uses the small mark.
SMALL_MARK_BELOW = 24
# The horizontal lockup, relative to the box's side: a header's 34 px box, 11 px gap and
# 18 px wordmark.
LOCKUP_GAP = 0.32
LOCKUP_WORD = 0.53


def parse_path(d: str) -> list[tuple[str, list[float]]]:
    """Split absolute M/L/H/V/Q/Z path data into (command, numbers) pairs."""
    parts = re.findall(r"([A-Za-z])([^A-Za-z]*)", d)
    for command, _ in parts:
        if command not in "MLHVQZ":
            raise ValueError(
                f"unsupported path command {command!r}; keep the source absolute M/L/H/V/Q/Z"
            )
    return [(command, [float(n) for n in re.findall(r"-?[\d.]+", args)]) for command, args in parts]


def path_points(d: str) -> list[tuple[float, float]]:
    """Every on-curve and control point; the mark's control points lie inside its outline."""
    x = y = start_x = start_y = 0.0
    points = []
    for command, args in parse_path(d):
        if command in "ML":
            for i in range(0, len(args), 2):
                x, y = args[i], args[i + 1]
                points.append((x, y))
            if command == "M":
                start_x, start_y = args[0], args[1]
        elif command == "Z":
            x, y = start_x, start_y  # closing returns the pen to the subpath's start
        elif command == "H":
            for x in args:
                points.append((x, y))
        elif command == "V":
            for y in args:
                points.append((x, y))
        elif command == "Q":
            for i in range(0, len(args), 4):
                points.append((args[i], args[i + 1]))
                x, y = args[i + 2], args[i + 3]
                points.append((x, y))
    return points


def bounds(paths: list[dict]) -> tuple[float, float, float, float]:
    """(min x, min y, max x, max y) of the mark on its 100 grid."""
    points = [point for p in paths for point in path_points(p["d"])]
    xs = [x for x, _ in points]
    ys = [y for _, y in points]
    return min(xs), min(ys), max(xs), max(ys)


def num(value: float) -> str:
    return f"{round(value, 3):g}"


def write(path: str, content: str) -> Path:
    target = ROOT / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content + "\n")
    return target


def svg(width: int, height: int, content: str, label: str = "DossierMD") -> str:
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" role="img" aria-label="{label}">{content}</svg>'
    )


def mark(
    color: str,
    highlight: str | None = None,
    transform: str = "",
    *,
    paths: list[dict] | None = None,
) -> str:
    content = "".join(
        f'<path fill="{highlight if p["id"] == "highlight" and highlight else color}" '
        + (f'fill-rule="{p["fill-rule"]}" ' if "fill-rule" in p else "")
        + f'd="{p["d"]}"/>'
        for p in (PATHS if paths is None else paths)
    )
    return f'<g transform="{transform}">{content}</g>' if transform else content


def text(
    value: str,
    x: float,
    y: float,
    size: float,
    color: str,
    *,
    serif: bool = False,
    weight: int = 400,
) -> str:
    """Outline the vendored typefaces: delivered SVGs need no installed fonts."""
    font = DISPLAY if serif else UI
    glyphs = font.getGlyphSet(location={"wght": weight})
    cmap = font.getBestCmap()
    cursor = 0.0
    parts = []
    for letter in value:
        glyph = glyphs[cmap[ord(letter)]]
        pen = SVGPathPen(glyphs)
        glyph.draw(pen)
        parts.append(f'<path transform="translate({cursor:g} 0)" d="{pen.getCommands()}"/>')
        cursor += glyph.width
    scale = size / font["head"].unitsPerEm
    return (
        f'<g fill="{color}" transform="translate({x:g} {y:g}) '
        f'scale({scale:g} {-scale:g})">{"".join(parts)}</g>'
    )


def text_width(value: str, size: float, *, serif: bool = False, weight: int = 400) -> float:
    font = DISPLAY if serif else UI
    glyphs = font.getGlyphSet(location={"wght": weight})
    cmap = font.getBestCmap()
    return sum(glyphs[cmap[ord(letter)]].width for letter in value) * size / font["head"].unitsPerEm


def wordmark(x: float, y: float, size: float, color: str, accent: str, gap: float = 0) -> str:
    width = text_width("Dossier", size, weight=600) + gap
    return text("Dossier", x, y, size, color, weight=600) + text(
        "MD", x + width, y, size, accent, weight=600
    )


def rounded_square(x: float, side: float, radius: float) -> str:
    """Path data for a rounded square, so it can share an even-odd path with the mark."""
    far, r = x + side, radius
    arc = f"A{num(r)} {num(r)} 0 0 1"
    return (
        f"M{num(x + r)} {num(x)}H{num(far - r)}{arc} {num(far)} {num(x + r)}"
        f"V{num(far - r)}{arc} {num(far - r)} {num(far)}H{num(x + r)}{arc} {num(x)} {num(far - r)}"
        f"V{num(x + r)}{arc} {num(x + r)} {num(x)}Z"
    )


def boxed(
    box: str,
    body: str | None,
    highlight: str | None = None,
    transform: str = "",
    *,
    paths: list[dict] | None = None,
) -> str:
    """The boxed D on a 100 grid. With no `body` colour the D is knocked out of a one-colour box."""
    _, min_y, _, max_y = bounds(PATHS)
    scale = BOX_MARK_HEIGHT / (max_y - min_y)
    # Drawn in the mark's own frame (its centre is 50,50): the box is the 0..100 square mapped back.
    side = 100 / scale
    square = rounded_square(50 - side / 2, side, BOX_RADIUS / scale)
    if body is None:
        outline = next(p["d"] for p in (PATHS if paths is None else paths) if p["id"] == "body")
        content = f'<path fill="{box}" fill-rule="evenodd" d="{square}{outline}"/>'
    else:
        content = f'<path fill="{box}" d="{square}"/>' + mark(body, highlight, paths=paths)
    inner = f'<g transform="translate(50 50) scale({scale:g}) translate(-50 -50)">{content}</g>'
    return f'<g transform="{transform}">{inner}</g>' if transform else inner


def small_for(box_side: float) -> list[dict]:
    """The paths a box of this size draws its D with."""
    return SMALL_PATHS if box_side * BOX_MARK_HEIGHT / 100 < SMALL_MARK_BELOW else PATHS


# Boxed colourways: (box, D, fold, wordmark, wordmark accent). Reversed is a cream box, as the old
# letter box was on dark surfaces (owner, 2026-10-19). Ink knocks the D out.
COLOURWAYS = {
    "primary": (COLORS["teal"], COLORS["paper"], COLORS["mint"], COLORS["ink"], COLORS["teal"]),
    "reversed": (COLORS["cream"], COLORS["teal"], COLORS["mint"], COLORS["paper"], COLORS["paper"]),
    "ink": (COLORS["ink"], None, None, COLORS["ink"], COLORS["ink"]),
}


def cap_height(size: float) -> float:
    return UI["OS/2"].sCapHeight * size / UI["head"].unitsPerEm


def lockup(name: str, x: float, y: float, side: float) -> tuple[str, float]:
    """The horizontal lockup: a `side` box at (x, y), the wordmark centred on it; and its width."""
    box, body, highlight, color, accent = COLOURWAYS[name]
    word = side * LOCKUP_WORD
    word_x = x + side * (1 + LOCKUP_GAP)
    art = boxed(box, body, highlight, f"translate({num(x)} {num(y)}) scale({num(side / 100)})")
    art += wordmark(word_x, y + side / 2 + cap_height(word) / 2, word, color, accent)
    return art, word_x - x + text_width("DossierMD", word, weight=600)


def mark_files() -> None:
    """Per-client copies of the mark, so each app's one BrandMark draws the source paths."""
    body, highlight = (
        next(p["d"] for p in PATHS if p["id"] == name) for name in ("body", "highlight")
    )
    small_body = next(p["d"] for p in SMALL_PATHS if p["id"] == "body")
    min_x, min_y, max_x, max_y = bounds(PATHS)
    box = [num(min_x), num(min_y), num(max_x - min_x), num(max_y - min_y)]
    c = {name: COLORS[name] for name in ("teal", "mint", "paper", "cream", "ink")}
    header = "// GENERATED by scripts/build_brand.py from brand/source/mark.svg — do not edit.\n"
    rebuild = "Rebuild: python3 scripts/build_brand.py; pinned by scripts/brand-assets.test.mjs."
    write(
        "shared/src/brand/markPaths.ts",
        header + "// Twins: android/app/src/main/java/com/dossiermd/ui/BrandMarkPaths.kt ↔ "
        "ios/DossierMD/UI/BrandMarkPaths.swift.\n"
        f"// Drawn by ./BrandMark.tsx. {rebuild}\n\n"
        "/** The mark's body on its 100 grid: outer silhouette + open counter. Fill even-odd. */\n"
        f'export const MARK_BODY = "{body}";\n'
        "/** The mint fold in the upper-left corner. */\n"
        f'export const MARK_HIGHLIGHT = "{highlight}";\n'
        "/** brand/source/mark-small.svg's body: the same silhouette, a thicker bowl. */\n"
        f'export const MARK_BODY_SMALL = "{small_body}";\n'
        "/** The mark's extent on the 100 grid; bare marks crop to it. */\n"
        f"export const MARK_BOUNDS = {{ x: {box[0]}, y: {box[1]}, width: {box[2]}, "
        f"height: {box[3]} }} as const;\n"
        "/** The boxed D on its box's 100 grid: corner radius, and the D's height, centred. */\n"
        f"export const MARK_BOX = {{ radius: {BOX_RADIUS}, markHeight: {BOX_MARK_HEIGHT} }} "
        "as const;\n"
        "/** A D drawn shorter than this many px uses MARK_BODY_SMALL. */\n"
        f"export const SMALL_MARK_BELOW = {SMALL_MARK_BELOW};\n"
        "/** Fixed brand colours (brand/tokens.json): the mark never takes a theme accent. */\n"
        "export const BRAND_COLORS = { "
        + ", ".join(f'{name}: "{value}"' for name, value in c.items())
        + " } as const;",
    )
    write(
        "android/app/src/main/java/com/dossiermd/ui/BrandMarkPaths.kt",
        header
        + "// Twins: shared/src/brand/markPaths.ts ↔ ios/DossierMD/UI/BrandMarkPaths.swift.\n"
        f"// Drawn by BrandMark.kt. {rebuild}\n"
        "package com.dossiermd.ui\n\n"
        "/** The DossierMD mark on its 100 grid: [BODY] (fill even-odd) and the mint fold "
        "[HIGHLIGHT]. */\n"
        "internal object BrandMarkPaths {\n"
        f'    const val BODY = "{body}"\n'
        f'    const val HIGHLIGHT = "{highlight}"\n'
        "    // brand/source/mark-small.svg's body: the same silhouette, a thicker bowl.\n"
        f'    const val BODY_SMALL = "{small_body}"\n\n'
        "    // The mark's extent on the 100 grid; bare marks crop to it.\n"
        f"    const val MIN_X = {box[0]}f\n"
        f"    const val MIN_Y = {box[1]}f\n"
        f"    const val WIDTH = {box[2]}f\n"
        f"    const val HEIGHT = {box[3]}f\n\n"
        "    // The boxed D on its box's 100 grid: corner radius, and the D's height, centred.\n"
        f"    const val BOX_RADIUS = {BOX_RADIUS}f\n"
        f"    const val BOX_MARK_HEIGHT = {BOX_MARK_HEIGHT}f\n\n"
        "    // A D drawn shorter than this many dp uses BODY_SMALL.\n"
        f"    const val SMALL_MARK_BELOW = {SMALL_MARK_BELOW}f\n\n"
        "    // Fixed brand colours (brand/tokens.json), ARGB.\n"
        + "".join(
            f"    const val {name.upper()} = 0xFF{value[1:].upper()}\n" for name, value in c.items()
        )
        + "}",
    )

    def swift_path(d: str) -> str:
        x = y = start_x = start_y = 0.0
        lines = []
        for command, args in parse_path(d):
            if command == "Z":
                lines.append("path.closeSubpath()")
                x, y = start_x, start_y  # closing returns the pen to the subpath's start
                continue
            if command == "M":
                start_x, start_y = args[0], args[1]
            if command == "H":
                pairs = [(value, y) for value in args]
            elif command == "V":
                pairs = [(x, value) for value in args]
            else:
                pairs = list(zip(args[::2], args[1::2], strict=True))
            if command == "Q":
                for (cx, cy), (x, y) in zip(pairs[::2], pairs[1::2], strict=True):
                    lines.append(
                        f"path.addQuadCurve(to: CGPoint(x: {num(x)}, y: {num(y)}), "
                        f"control: CGPoint(x: {num(cx)}, y: {num(cy)}))"
                    )
                continue
            for index, (x, y) in enumerate(pairs):
                call = "move" if command == "M" and index == 0 else "addLine"
                lines.append(f"path.{call}(to: CGPoint(x: {num(x)}, y: {num(y)}))")
        return "".join(f"        {line}\n" for line in lines)

    def rgb(value: str) -> str:
        r, g, b = (int(value[i : i + 2], 16) for i in (1, 3, 5))
        return f"Color(.sRGB, red: {r} / 255, green: {g} / 255, blue: {b} / 255)"

    write(
        "ios/DossierMD/UI/BrandMarkPaths.swift",
        header + "// Twins: shared/src/brand/markPaths.ts ↔ "
        "android/app/src/main/java/com/dossiermd/ui/BrandMarkPaths.kt.\n"
        f"// Drawn by UI/BrandMark.swift. {rebuild}\n"
        "import SwiftUI\n\n"
        "/// The DossierMD mark on its 100 grid: `body()` (fill even-odd) and the mint fold "
        "`highlight()`;\n/// `bodySmall()` is brand/source/mark-small.svg's body.\n"
        "enum BrandMarkPaths {\n"
        "    /// The mark's extent on the 100 grid; bare marks crop to it.\n"
        f"    static let bounds = CGRect(x: {box[0]}, y: {box[1]}, width: {box[2]}, "
        f"height: {box[3]})\n"
        "    /// The boxed D on its box's 100 grid: corner radius, and the D's height, centred.\n"
        f"    static let boxRadius: CGFloat = {BOX_RADIUS}\n"
        f"    static let boxMarkHeight: CGFloat = {BOX_MARK_HEIGHT}\n"
        "    /// A D drawn shorter than this many points uses `bodySmall()`.\n"
        f"    static let smallMarkBelow: CGFloat = {SMALL_MARK_BELOW}\n"
        "    // Fixed brand colours (brand/tokens.json).\n"
        + "".join(f"    static let {name} = {rgb(value)}\n" for name, value in c.items())
        + "".join(
            f"\n    static func {name}() -> Path {{\n        var path = Path()\n"
            f"{swift_path(d)}        return path\n    }}\n"
            for name, d in (("body", body), ("highlight", highlight), ("bodySmall", small_body))
        )
        + "}",
    )


def templates() -> None:
    """Store-screenshot frames: the headline is outlined so previews render the same anywhere."""
    c = COLORS
    label = "Place a privacy-reviewed screenshot here"
    for name, width, height, layout in [
        (
            "app-store-6.9",
            1320,
            2868,
            (96, 110, 52, 118, 430, 130, (150, 760, 1020, 1940), 40),
        ),
        ("play-phone", 1080, 1920, (64, 70, 40, 88, 300, 98, (120, 500, 840, 1300), 32)),
    ]:
        margin, top, word, size, baseline, leading, frame, label_size = layout
        lines = (
            ("Your story,", "in one dossier.")
            if width == 1320
            else ("A dossier for", "your story.")
        )
        fx, fy, fw, fh = frame
        content = f'<rect width="{width}" height="{height}" fill="{c["cream"]}"/>'
        content += lockup("primary", margin, top, word / LOCKUP_WORD)[0]
        content += text(lines[0], margin, baseline, size, c["ink"], serif=True)
        content += text(lines[1], margin, baseline + leading, size, c["teal"], serif=True)
        content += (
            f'<rect x="{fx}" y="{fy}" width="{fw}" height="{fh}" rx="{fw // 10}" '
            f'fill="{c["paper"]}" stroke="{c["border"]}" stroke-width="6" '
            'stroke-dasharray="24 18"/>'
        )
        content += text(
            label,
            fx + (fw - text_width(label, label_size)) / 2,
            fy + fh / 2,
            label_size,
            c["muted"],
        )
        content += text("dossiermd.com", margin, height - 60, word * 0.66, c["teal"], weight=600)
        export(f"templates/{name}", width, height, content, opaque=True)


def guide_art() -> None:
    """Illustrations for brand-guide.html: clear space, minimum sizes and misuse."""
    c = COLORS
    # The horizontal lockup, and clear space of a quarter of the box's width around it.
    side = 100
    width = lockup("primary", 0, 0, side)[1]
    left, top = 320 - width / 2, 110 - side / 2
    right, bottom = left + width, top + side
    space = side / 4
    clear = (
        f'<rect width="640" height="260" fill="{c["paper"]}"/>'
        f'<rect x="{num(left - space)}" y="{num(top - space)}" '
        f'width="{num(right - left + 2 * space)}" height="{num(bottom - top + 2 * space)}" '
        f'fill="{c["mint"]}" opacity=".35"/>'
        f'<rect x="{num(left)}" y="{num(top)}" width="{num(right - left)}" '
        f'height="{num(bottom - top)}" fill="{c["paper"]}"/>'
        + lockup("primary", left, top, side)[0]
        + f'<path d="M{num(left - space)} {num(bottom + space + 14)}h{num(space)}" '
        f'stroke="{c["teal"]}" stroke-width="2"/>'
        + text("x = 1/4 of the box's width", left - space, bottom + space + 44, 16, c["muted"])
    )
    write("brand/guide/clear-space.svg", svg(640, 260, clear, "Clear space around the logo"))
    strip = f'<rect width="520" height="200" fill="{c["paper"]}"/>'
    small_tile = f'<rect width="100" height="100" rx="22" fill="{c["teal"]}"/>' + mark(
        c["paper"], c["mint"], paths=SMALL_PATHS
    )
    strip += f'<g transform="translate(40 92) scale(.16)">{small_tile}</g>'
    strip += text("16 px favicon", 26, 150, 14, c["muted"])
    for x, height in [(170, 24), (280, 32), (400, 48)]:
        strip += boxed(
            c["teal"],
            c["paper"],
            c["mint"],
            f"translate({x} {108 - height}) scale({height / 100:g})",
            paths=small_for(height),
        )
        strip += text(f"{height} px", x, 150, 14, c["muted"])
    write("brand/guide/min-size.svg", svg(520, 200, strip, "Minimum sizes"))
    badge = (
        f'<circle cx="214" cy="26" r="14" fill="{c["clay"]}"/>'
        f'<path d="M208 20l12 12M220 20l-12 12" stroke="{c["paper"]}" stroke-width="3" '
        'stroke-linecap="round"/>'
    )
    centred = "translate(120 80) scale(.8) {} translate(-50 -50)"
    logo = (c["teal"], c["paper"], c["mint"])
    hatching = (
        '<defs><pattern id="busy" width="16" height="16" patternUnits="userSpaceOnUse" '
        f'patternTransform="rotate(45)"><rect width="8" height="16" fill="{c["ochre"]}"/>'
        f'<rect x="8" width="8" height="16" fill="{c["plum"]}"/></pattern></defs>'
        '<rect width="240" height="160" fill="url(#busy)"/>'
    )
    shadow = (
        '<defs><filter id="shadow"><feDropShadow dx="4" dy="6" stdDeviation="4" '
        'flood-opacity=".45"/></filter></defs>'
    )
    for name, label, art in [
        (
            "stretch",
            "Do not stretch the mark",
            boxed(*logo, centred.format("scale(1.5 1)")),
        ),
        (
            "rotate",
            "Do not rotate the mark",
            boxed(*logo, centred.format("rotate(12)")),
        ),
        (
            "recolour",
            "Do not recolour the mark",
            boxed(c["clay"], c["paper"], c["steel"], centred.format("")),
        ),
        (
            "shadow",
            "Do not add shadows or effects",
            shadow + f'<g filter="url(#shadow)">{boxed(*logo, centred.format(""))}</g>',
        ),
        (
            "busy",
            "Do not place the mark on busy imagery",
            hatching + boxed(*logo, centred.format("")),
        ),
        ("split", "Do not split the wordmark", wordmark(28, 92, 30, c["ink"], c["teal"], gap=34)),
    ]:
        background = (
            "" if name == "busy" else f'<rect width="240" height="160" fill="{c["cream"]}"/>'
        )
        write(f"brand/guide/misuse-{name}.svg", svg(240, 160, background + art + badge, label))


def export(path: str, width: int, height: int, content: str, *, opaque: bool = False) -> None:
    source = write(f"brand/{path}.svg", svg(width, height, content))
    scale = 4 if path.startswith("logos/") else 1
    RASTERS.append(
        {
            "source": str(source),
            "target": str(BRAND / f"{path}.png"),
            "width": width * scale,
            "height": height * scale,
            "opaque": opaque,
        }
    )


def raster(source: Path, target: str, size: int, *, opaque: bool = False) -> None:
    RASTERS.append(
        {
            "source": str(source),
            "target": str(BRAND / target),
            "width": size,
            "height": size,
            "opaque": opaque,
        }
    )


def chapters(x: int, y: int, scale: float = 1) -> str:
    """Decorative motif: the mark on a mint halo above a short life-line of chapters."""
    c = COLORS
    return (
        f'<g transform="translate({x} {y}) scale({scale})">'
        f'<circle cx="50" cy="50" r="43" fill="{c["mint"]}" opacity=".22"/>'
        + mark(c["teal"], c["mint"])
        + f'<path d="M8 88C32 99 56 79 91 90" fill="none" stroke="{c["sage"]}" '
        'stroke-width=".8"/>'
        f'<circle cx="8" cy="88" r="3" fill="{c["sage"]}"/>'
        f'<circle cx="48" cy="89" r="2.5" fill="{c["mint"]}"/>'
        f'<circle cx="91" cy="90" r="3.5" fill="{c["clay"]}"/></g>'
    )


def vector_paths(paths: list[dict], *, monochrome: bool = False) -> str:
    """VectorDrawable paths from the very same source data; even-odd only where the SVG says so."""
    c = COLORS
    return "".join(
        f'<path android:fillColor="'
        f'{"#FFFFFF" if monochrome else c["mint"] if p["id"] == "highlight" else c["paper"]}" '
        + (
            f'android:fillType="{"evenOdd" if p["fill-rule"] == "evenodd" else "nonZero"}" '
            if "fill-rule" in p
            else ""
        )
        + f'android:pathData="{p["d"]}"/>'
        for p in paths
    )


def cropped_box(paths: list[dict], margin: float) -> tuple[float, float, float]:
    """(side, translate x, translate y) of a square viewport centred on the mark plus a margin."""
    min_x, min_y, max_x, max_y = bounds(paths)
    side = max(max_x - min_x, max_y - min_y) + 2 * margin
    return side, (side - (max_x - min_x)) / 2 - min_x, (side - (max_y - min_y)) / 2 - min_y


def cropped_vector(paths: list[dict], dp: int, margin: float) -> str:
    """A plain monochrome drawable whose square viewport hugs the mark plus a margin."""
    side, tx, ty = cropped_box(paths, margin)
    return (
        '<vector xmlns:android="http://schemas.android.com/apk/res/android" '
        f'android:width="{dp}dp" android:height="{dp}dp" android:viewportWidth="{num(side)}" '
        f'android:viewportHeight="{num(side)}"><group android:translateX="{num(tx)}" '
        f'android:translateY="{num(ty)}">{vector_paths(paths, monochrome=True)}</group></vector>'
    )


def main() -> None:
    c = COLORS
    headline = ("A dossier for", "your story.")
    descriptor = ("Your records. Your history.", "A private place to keep them.")
    feature_headline = ("Your story,", "in one dossier.")
    # Transparent logos; type is outlined, while the mark has one editable source. The lockups
    # use the boxed D, as every product header does; mark-* is the bare D, for artwork.
    for name, color, accent, highlight in [
        ("primary", c["ink"], c["teal"], c["mint"]),
        ("reversed", c["paper"], c["paper"], c["mint"]),
        ("ink", c["ink"], c["ink"], c["ink"]),
    ]:
        export(f"logos/mark-{name}", 100, 100, mark(accent, highlight))
        export(f"logos/wordmark-{name}", 322, 72, wordmark(8, 52, 46, color, accent))
    # The stacked lockup: the box centred above the wordmark, for narrow or centred layouts.
    word = text_width("DossierMD", 40, weight=600)
    side = 40 / LOCKUP_WORD
    stacked = round(max(word, side) + 24)
    baseline = 12 + side + 22 + cap_height(40)
    for name, (box, body, highlight, color, accent) in COLOURWAYS.items():
        art, width = lockup(name, 0, 0, 100)
        export(f"logos/logo-{name}", math.ceil(width), 100, art)
        export(f"logos/mark-boxed-{name}", 100, 100, boxed(box, body, highlight))
        export(
            f"logos/logo-stacked-{name}",
            stacked,
            round(baseline + 14),
            boxed(
                box,
                body,
                highlight,
                f"translate({num((stacked - side) / 2)} 12) scale({num(side / 100)})",
            )
            + wordmark((stacked - word) / 2, baseline, 40, color, accent),
        )
    # The tile: the app-icon square and the source of the larger favicons. Headers use the box.
    tile = f'<rect width="100" height="100" rx="22" fill="{c["teal"]}"/>' + mark(
        c["paper"], c["mint"]
    )
    export("logos/tile", 100, 100, tile)
    icon = f'<rect width="100" height="100" fill="{c["teal"]}"/>' + mark(c["paper"], c["mint"])
    icon_source = write("brand/app-icons/app-icon.svg", svg(100, 100, icon))
    raster(icon_source, "app-icons/app-icon-ios-1024.png", 1024, opaque=True)
    raster(icon_source, "app-icons/app-icon-play-512.png", 512)
    raster(icon_source, "app-icons/apple-touch-icon.png", 180, opaque=True)
    # Browsers draw favicon.svg at 16 px, so it uses the small mark; larger sizes use the tile.
    favicon = write(
        "brand/app-icons/favicon.svg",
        svg(
            100,
            100,
            f'<rect width="100" height="100" rx="22" fill="{c["teal"]}"/>'
            + mark(c["paper"], c["mint"], paths=SMALL_PATHS),
        ),
    )
    raster(favicon, "app-icons/favicon-16.png", 16)
    for size in [32, 48, 192, 512]:
        raster(BRAND / "logos/tile.svg", f"app-icons/favicon-{size}.png", size)
    # Centred on the 108 grid (the mark's centre is 50,50) and inside the 66 dp safe circle.
    transform = "translate(20 20) scale(.68)"
    export(
        "app-icons/android-adaptive-foreground", 108, 108, mark(c["paper"], c["mint"], transform)
    )
    write(
        "brand/app-icons/android-monochrome.svg",
        svg(108, 108, mark("#FFFFFF", transform=transform)),
    )
    # Status-bar icon: single colour, the small mark filling 20 of its 24 dp.
    small_min_x, small_min_y, small_max_x, small_max_y = bounds(SMALL_PATHS)
    notify_margin = max(small_max_x - small_min_x, small_max_y - small_min_y) / 10
    side, tx, ty = cropped_box(SMALL_PATHS, notify_margin)
    write(
        "brand/app-icons/android-notification.svg",
        '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" '
        f'viewBox="0 0 {num(side)} {num(side)}" role="img" aria-label="DossierMD">'
        + mark("#FFFFFF", transform=f"translate({num(tx)} {num(ty)})", paths=SMALL_PATHS)
        + "</svg>",
    )
    templates()
    guide_art()
    mark_files()
    og = f'<rect width="1200" height="630" fill="{c["cream"]}"/>'
    og += lockup("primary", 72, 40, 30 / LOCKUP_WORD)[0]
    og += text(headline[0], 72, 268, 65, c["ink"], serif=True)
    og += text(headline[1], 72, 346, 65, c["teal"], serif=True)
    og += text(descriptor[0], 74, 421, 25, c["muted"])
    og += text(descriptor[1], 74, 456, 25, c["muted"])
    og += text("dossiermd.com", 74, 562, 21, c["teal"], weight=600) + chapters(775, 128, 3.6)
    export("social/og-image", 1200, 630, og, opaque=True)
    for name, height, baseline, art_y in [
        ("social-square", 1080, 300, 520),
        ("social-story", 1920, 530, 1000),
    ]:
        content = f'<rect width="1080" height="{height}" fill="{c["cream"]}"/>'
        content += lockup("primary", 80, 70, 40 / LOCKUP_WORD)[0]
        content += text(headline[0], 80, baseline, 86, c["ink"], serif=True)
        content += text(headline[1], 80, baseline + 98, 86, c["teal"], serif=True)
        content += text(descriptor[0], 84, baseline + 170, 30, c["muted"])
        content += text(descriptor[1], 84, baseline + 214, 30, c["muted"])
        content += chapters(460, art_y, 5 if height == 1080 else 5.8)
        content += text("dossiermd.com", 84, height - 105, 28, c["teal"], weight=600)
        export(f"social/{name}", 1080, height, content, opaque=True)
    banner = f'<rect width="1500" height="500" fill="{c["cream"]}"/>'
    banner += wordmark(72, 111, 38, c["ink"], c["teal"])
    banner += text(" ".join(headline), 72, 260, 65, c["ink"], serif=True)
    banner += text(" ".join(descriptor), 76, 330, 28, c["muted"])
    export("social/social-banner", 1500, 500, banner + chapters(1130, 70, 3.2), opaque=True)
    feature = f'<rect width="1024" height="500" fill="{c["cream"]}"/>'
    feature += wordmark(60, 84, 30, c["ink"], c["teal"])
    feature += text(feature_headline[0], 60, 227, 66, c["ink"], serif=True)
    feature += text(feature_headline[1], 60, 310, 66, c["teal"], serif=True)
    feature += text("One private health record.", 64, 383, 26, c["muted"])
    export("social/play-feature-graphic", 1024, 500, feature + chapters(652, 115, 3.1), opaque=True)
    css = ":root {\n" + "".join(f"  --dm-{name}: {value};\n" for name, value in c.items())
    write(
        "brand/tokens.css",
        css + '  --dm-font-display: "Newsreader", Georgia, serif;\n'
        '  --dm-font-body: "Hanken Grotesk", system-ui, sans-serif;\n}',
    )
    for name, source in [
        ("hanken-grotesk", "hanken_grotesk_variable.ttf"),
        ("newsreader", "newsreader_variable.ttf"),
    ]:
        (BRAND / "fonts").mkdir(exist_ok=True)
        shutil.copyfile(FONT_DIR / source, BRAND / f"fonts/{name}.ttf")
    write(
        "brand/fonts/fonts.css",
        '@font-face { font-family: "Hanken Grotesk"; font-style: normal; '
        "font-weight: 100 900; font-display: swap; "
        'src: url("hanken-grotesk.ttf") format("truetype"); }\n'
        '@font-face { font-family: "Newsreader"; font-style: normal; '
        "font-weight: 200 800; font-display: swap; "
        'src: url("newsreader.ttf") format("truetype"); }',
    )
    # Convert everything in one process with web's lockfile-pinned Sharp dependency.
    subprocess.run(  # noqa: S603 — fixed, tracked helper with no shell
        [shutil.which("node"), str(ROOT / "scripts/render_brand.mjs")],
        input=json.dumps(RASTERS),
        text=True,
        check=True,
        cwd=ROOT,
    )
    # Each ico frame is its own render: 16 px from the small mark, 32/48 from the tile.
    frames = [Image.open(BRAND / f"app-icons/favicon-{size}.png") for size in (16, 32, 48)]
    frames[-1].save(
        BRAND / "app-icons/favicon.ico",
        sizes=[(16, 16), (32, 32), (48, 48)],
        append_images=frames[:-1],
    )
    # Every client that serves the icons from its public/ folder (web, admin, ...) gets new copies.
    for public in sorted(path.parent for path in ROOT.glob("*/public/favicon.svg")):
        for name in ["favicon.svg", "favicon.ico", "apple-touch-icon.png"]:
            shutil.copyfile(BRAND / f"app-icons/{name}", public / name)
    # The archive viewer opens over file:// beside no favicon file, so its icon is a data URI.
    viewer = ROOT / "viewer/index.html"
    icon_link = (
        '<link rel="icon" type="image/svg+xml" href="data:image/svg+xml,'
        + quote((BRAND / "app-icons/favicon.svg").read_text().strip(), safe="")
        + '" />'
    )
    page = viewer.read_text()
    if '<link rel="icon"' in page:
        page = re.sub(r'<link rel="icon"[^>]*>', lambda _: icon_link, page)
    else:
        page = page.replace("<title>__TITLE__</title>", f"<title>__TITLE__</title>\n  {icon_link}")
    viewer.write_text(page)
    for og_image in sorted(ROOT.glob("*/public/og-image.png")):
        shutil.copyfile(BRAND / "social/og-image.png", og_image)
    ios = ROOT / "ios/DossierMD/Resources/Assets.xcassets/AppIcon.appiconset"
    shutil.copyfile(BRAND / "app-icons/app-icon-ios-1024.png", ios / "AppIcon.png")
    write(
        str((ios / "Contents.json").relative_to(ROOT)),
        json.dumps(
            {
                "images": [
                    {
                        "filename": "AppIcon.png",
                        "idiom": "universal",
                        "platform": "ios",
                        "size": "1024x1024",
                    }
                ],
                "info": {"author": "xcode", "version": 1},
            },
            indent=2,
        ),
    )

    # VectorDrawable scales the very same source paths; themed/Wear icons keep both.
    def adaptive(monochrome: bool = False) -> str:
        return (
            '<vector xmlns:android="http://schemas.android.com/apk/res/android" '
            'android:width="108dp" android:height="108dp" android:viewportWidth="108" '
            'android:viewportHeight="108"><group android:translateX="20" '
            'android:translateY="20" android:scaleX="0.68" android:scaleY="0.68">'
            f"{vector_paths(PATHS, monochrome=monochrome)}</group></vector>"
        )

    background = (
        '<vector xmlns:android="http://schemas.android.com/apk/res/android" '
        'android:width="108dp" android:height="108dp" android:viewportWidth="108" '
        f'android:viewportHeight="108"><path android:fillColor="{c["teal"]}" '
        'android:pathData="M0 0H108V108H0Z"/></vector>'
    )
    drawable = "android/app/src/main/res/drawable/"
    for name, content in [
        ("ic_launcher_foreground", adaptive()),
        ("ic_launcher_monochrome", adaptive(True)),
        ("ic_launcher_background", background),
    ]:
        write(f"{drawable}{name}.xml", content)
        write(f"brand/app-icons/{name}.xml", content)
    # The Wear icon is a plain 24dp drawable, not an adaptive one, so the safe-zone transform
    # above would shrink the mark to ~11dp. Crop the viewport to the mark with a 6-unit margin
    # instead: the glyph fills ~20dp, like the icon it replaced.
    for target, content in [
        ("android/wear/src/main/res/drawable/ic_dossiermd.xml", cropped_vector(PATHS, 24, 6)),
        (f"{drawable}ic_stat_notify.xml", cropped_vector(SMALL_PATHS, 24, notify_margin)),
    ]:
        write(target, content)
        write(f"brand/app-icons/{Path(target).name}", content)
    for name in ["ic_launcher", "ic_launcher_round"]:
        write(
            f"android/app/src/main/res/mipmap-anydpi/{name}.xml",
            '<adaptive-icon xmlns:android="http://schemas.android.com/apk/res/android">\n'
            '  <background android:drawable="@drawable/ic_launcher_background"/>\n'
            '  <foreground android:drawable="@drawable/ic_launcher_foreground"/>\n'
            '  <monochrome android:drawable="@drawable/ic_launcher_monochrome"/>\n'
            "</adaptive-icon>",
        )
    pack = BRAND / "DossierMD-media-pack.zip"
    with ZipFile(pack, "w", ZIP_DEFLATED) as archive:
        for file in sorted(BRAND.rglob("*")):
            if file.is_file() and file != pack:
                info = ZipInfo(
                    str(Path("DossierMD-media-pack") / file.relative_to(BRAND)),
                    date_time=(2026, 1, 1, 0, 0, 0),
                )
                info.compress_type = ZIP_DEFLATED
                info.external_attr = 0o644 << 16
                archive.writestr(info, file.read_bytes())
    print(f"Built {len(RASTERS)} raster exports and platform icons; media pack: {pack}")
    print(
        "If the mark changed, also: npm run build:viewer (commit app/export/viewer_assets/), "
        "rebuild any page that embeds a copy of the viewer, and re-record the Android sign-in "
        "goldens (./gradlew :app:recordRoborazziDebug). See brand/README.md."
    )


if __name__ == "__main__":
    main()
