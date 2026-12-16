import type { CSSProperties } from "react";
import {
  BRAND_COLORS,
  MARK_BODY,
  MARK_BODY_SMALL,
  MARK_BOUNDS,
  MARK_BOX,
  MARK_HIGHLIGHT,
  SMALL_MARK_BELOW,
} from "./markPaths";

/**
 * The DossierMD mark — the one logo component for web, site, admin and the archive viewer.
 * Twins: Android `ui/BrandMark.kt` ↔ iOS `UI/BrandMark.swift` (same variants; all three draw the
 * paths `scripts/build_brand.py` generates from `brand/source/mark.svg`).
 *
 * - `boxed` draws the D in its rounded box, the logo in every header; without it the bare D.
 * - `auto` (default) follows the page's theme through CSS variables: bare, `--dm-mark-body` /
 *   `--dm-mark-highlight`; boxed, `--dm-mark-box` / `--dm-mark-box-body` / `--dm-mark-box-highlight`.
 *   Teal (a teal box) unless a theme sets them: `.dark` → paper (a cream box), `.high-contrast` → the
 *   text colour.
 * - `primary` / `reversed` / `ink` are the kit's three colourways. A boxed `ink` is one colour with
 *   the D cut out of the box.
 *
 * Colours are fixed brand colours, never the theme accent: the kit forbids recolouring the logo.
 * Bare marks crop to the mark, so `size` is its height; a boxed mark is a `size` square. A D drawn
 * under 24 px uses the purpose-made small mark. Without `title` the mark is hidden from assistive
 * tech (the wordmark or link beside it carries the name).
 */
export type BrandMarkVariant = "auto" | "primary" | "reversed" | "ink";

const { teal, mint, paper, cream } = BRAND_COLORS;

const FILLS: Record<BrandMarkVariant, [body: string, highlight: string]> = {
  auto: [`var(--dm-mark-body, ${teal})`, `var(--dm-mark-highlight, ${mint})`],
  primary: [teal, mint],
  reversed: [paper, mint],
  ink: ["currentColor", "currentColor"],
};

/** [box, D, fold]; `ink` has only the box, with the D cut out of it. */
const BOX_FILLS: Record<BrandMarkVariant, [box: string, body?: string, highlight?: string]> = {
  auto: [
    `var(--dm-mark-box, ${teal})`,
    `var(--dm-mark-box-body, ${paper})`,
    `var(--dm-mark-box-highlight, ${mint})`,
  ],
  primary: [teal, paper, mint],
  reversed: [cream, teal, mint],
  ink: ["currentColor"],
};

// The box is drawn in the mark's own frame (centred on 50,50): the 0..100 square mapped back
// through the D's scale, so the box and the cut-out D can share one even-odd path.
const BOX_SCALE = MARK_BOX.markHeight / MARK_BOUNDS.height;
const BOX_TRANSFORM = `translate(50 50) scale(${BOX_SCALE}) translate(-50 -50)`;
const BOX_SQUARE = roundedSquare(50 - 50 / BOX_SCALE, 100 / BOX_SCALE, MARK_BOX.radius / BOX_SCALE);

function roundedSquare(x: number, side: number, r: number) {
  const far = x + side;
  const arc = `A${r} ${r} 0 0 1`;
  return (
    `M${x + r} ${x}H${far - r}${arc} ${far} ${x + r}V${far - r}${arc} ${far - r} ${far}` +
    `H${x + r}${arc} ${x} ${far - r}V${x + r}${arc} ${x + r} ${x}Z`
  );
}

const STYLE: CSSProperties = { flexShrink: 0 };

/** A var() fill goes in a style declaration: in a presentation attribute it is not guaranteed. */
const paint = (color: string) => (color.startsWith("var(") ? { style: { fill: color } } : { fill: color });

/** The body path for a D drawn `height` px tall. */
const bodyFor = (height: number) => (height < SMALL_MARK_BELOW ? MARK_BODY_SMALL : MARK_BODY);

export function BrandMark({
  variant = "auto",
  boxed = false,
  size = 28,
  className,
  title,
}: {
  variant?: BrandMarkVariant;
  boxed?: boolean;
  size?: number;
  className?: string;
  title?: string;
}) {
  const a11y = title ? { role: "img", "aria-label": title } : { "aria-hidden": true as const };
  if (boxed) {
    const [box, body, highlight] = BOX_FILLS[variant];
    const d = bodyFor((size * MARK_BOX.markHeight) / 100);
    return (
      <svg viewBox="0 0 100 100" width={size} height={size} className={className} style={STYLE} {...a11y}>
        <g transform={BOX_TRANSFORM}>
          {body === undefined || highlight === undefined ? (
            <path {...paint(box)} fillRule="evenodd" d={BOX_SQUARE + d} />
          ) : (
            <>
              <path {...paint(box)} d={BOX_SQUARE} />
              <path {...paint(body)} fillRule="evenodd" d={d} />
              <path {...paint(highlight)} d={MARK_HIGHLIGHT} />
            </>
          )}
        </g>
      </svg>
    );
  }
  const [body, highlight] = FILLS[variant];
  const { x, y, width, height } = MARK_BOUNDS;
  return (
    <svg
      viewBox={`${x} ${y} ${width} ${height}`}
      width={Math.round(((size * width) / height) * 100) / 100}
      height={size}
      className={className}
      style={STYLE}
      {...a11y}
    >
      <path {...paint(body)} fillRule="evenodd" d={bodyFor(size)} />
      <path {...paint(highlight)} d={MARK_HIGHLIGHT} />
    </svg>
  );
}
