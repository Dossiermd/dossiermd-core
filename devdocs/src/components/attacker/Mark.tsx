// A verdict mark, in the diagram language: the data's tier colour, an open padlock on a
// plain chip for plaintext, a closed padlock on a hatched chip for ciphertext. Two marks
// the diagram library does not have are built here in the same style: "partly readable"
// (open padlock on a chip hatched on one half) and "hash only" (a hash glyph, no hatching,
// because a hash is not ciphertext). "Out of reach" is an empty chip with a dash. The
// verdict is always written out too, so it never rests on colour or the glyph alone.
import clsx from "clsx";
import { VERDICT_WORD, type Tier, type Verdict } from "./model";
import styles from "./attacker.module.css";

function Svg({ children, size }: { children: React.ReactNode; size: number }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 16 16"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.5"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
    >
      {children}
    </svg>
  );
}

// The padlocks are the diagram library's own drawings (diagram/glyphs.tsx), repeated
// because that file is not exported.
function LockClosed({ size }: { size: number }) {
  return (
    <Svg size={size}>
      <rect x="3.25" y="7" width="9.5" height="6.75" rx="1.6" />
      <path d="M5.4 7V5.1a2.6 2.6 0 0 1 5.2 0V7" />
      <path d="M8 9.6v1.5" />
    </Svg>
  );
}
function LockOpen({ size }: { size: number }) {
  return (
    <Svg size={size}>
      <rect x="3.25" y="7" width="9.5" height="6.75" rx="1.6" />
      <path d="M5.4 7V4.4a2.6 2.6 0 0 1 5.05-.9" />
    </Svg>
  );
}
function HashGlyph({ size }: { size: number }) {
  return (
    <Svg size={size}>
      <path d="M6.2 2.75 5 13.25M11 2.75 9.8 13.25M3 6h10.5M2.5 10h10.5" />
    </Svg>
  );
}
function Dash({ size }: { size: number }) {
  return (
    <Svg size={size}>
      <path d="M5 8h6" />
    </Svg>
  );
}

const TIER_CLASS: Record<Tier, string> = { 0: styles.t0, 1: styles.t1, 2: styles.t2 };

const SHORT_WORD: Record<Verdict, string> = {
  open: "Readable",
  partial: "Partly",
  hash: "Hash",
  sealed: "Sealed",
  none: "",
};

export function Glyph({ verdict, size = 14 }: { verdict: Verdict; size?: number }) {
  switch (verdict) {
    case "open":
    case "partial":
      return <LockOpen size={size} />;
    case "sealed":
      return <LockClosed size={size} />;
    case "hash":
      return <HashGlyph size={size} />;
    default:
      return <Dash size={size} />;
  }
}

/**
 * The mark for one verdict. `word` shows the verdict's name beside the glyph: "short" in
 * the grid (it hides itself when the grid is narrow), "full" in text and panels.
 */
export function Mark({
  verdict,
  tier,
  word = "full",
  spoken = true,
}: {
  verdict: Verdict;
  tier?: Tier;
  word?: "full" | "short" | "none";
  /** Write the verdict out for screen readers. Off where the visible word already says it. */
  spoken?: boolean;
}) {
  const shown = word === "full" ? VERDICT_WORD[verdict] : word === "short" ? SHORT_WORD[verdict] : "";
  return (
    <span
      className={clsx(
        styles.mark,
        styles[`v-${verdict}`],
        tier !== undefined ? TIER_CLASS[tier] : styles.noTier,
        word === "short" && styles.markShort,
      )}
    >
      <span className={styles.markGlyph} aria-hidden="true">
        <Glyph verdict={verdict} />
      </span>
      {shown && (
        <span className={styles.markWord} aria-hidden={word === "short" ? true : undefined}>
          {shown}
        </span>
      )}
      {spoken && (word !== "full" || !shown) && <span className={styles.srOnly}>{VERDICT_WORD[verdict]}</span>}
    </span>
  );
}
