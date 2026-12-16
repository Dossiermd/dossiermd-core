// The diagram language's glyphs: one 16-unit grid, 1.5 strokes, round joins, drawn in
// currentColor so the surrounding token sets the colour. Every glyph is decorative
// (aria-hidden): the component that draws one also writes its meaning as text.
import type { ReactNode } from "react";

export type Shape = "service" | "store" | "actor" | "device" | "file" | "key" | "network";

function Svg({ children, size = 16 }: { children: ReactNode; size?: number }) {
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

/** A closed padlock: ciphertext. */
export function LockClosed({ size }: { size?: number }) {
  return (
    <Svg size={size}>
      <rect x="3.25" y="7" width="9.5" height="6.75" rx="1.6" />
      <path d="M5.4 7V5.1a2.6 2.6 0 0 1 5.2 0V7" />
      <path d="M8 9.6v1.5" />
    </Svg>
  );
}

/** An open padlock, shackle lifted and swung clear: plaintext. */
export function LockOpen({ size }: { size?: number }) {
  return (
    <Svg size={size}>
      <rect x="3.25" y="7" width="9.5" height="6.75" rx="1.6" />
      <path d="M5.4 7V4.4a2.6 2.6 0 0 1 5.05-.9" />
    </Svg>
  );
}

/** A key: something that encrypts, decrypts or wraps. */
export function KeyGlyph({ size }: { size?: number }) {
  return (
    <Svg size={size}>
      <circle cx="5" cy="8" r="2.75" />
      <path d="M7.75 8h6M11.5 8v2.25M13.75 8v1.6" />
    </Svg>
  );
}

/** A key with a small padlock on its bow: a key stored only in wrapped form. */
export function WrappedKeyGlyph({ size }: { size?: number }) {
  return (
    <Svg size={size}>
      <circle cx="5" cy="9.5" r="2.5" />
      <path d="M7.5 9.5h6.25M11.6 9.5v2M13.75 9.5v1.5" />
      <rect x="1.5" y="1.25" width="5.5" height="3.9" rx="0.9" strokeWidth="1.25" />
      <path d="M2.8 1.25V.9a1.45 1.45 0 0 1 2.9 0v.35" strokeWidth="1.25" />
    </Svg>
  );
}

/** One glyph per node shape, so the kind of thing is legible without colour. */
export function ShapeGlyph({ shape, size = 18 }: { shape: Shape; size?: number }) {
  switch (shape) {
    case "store":
      return (
        <Svg size={size}>
          <ellipse cx="8" cy="3.75" rx="5.25" ry="1.9" />
          <path d="M2.75 3.75v8.5c0 1.05 2.35 1.9 5.25 1.9s5.25-.85 5.25-1.9v-8.5" />
          <path d="M2.75 8c0 1.05 2.35 1.9 5.25 1.9s5.25-.85 5.25-1.9" />
        </Svg>
      );
    case "actor":
      return (
        <Svg size={size}>
          <circle cx="8" cy="5" r="2.6" />
          <path d="M2.9 14c.5-2.9 2.6-4.6 5.1-4.6s4.6 1.7 5.1 4.6" />
        </Svg>
      );
    case "device":
      return (
        <Svg size={size}>
          <rect x="4.25" y="1.5" width="7.5" height="13" rx="1.8" />
          <path d="M7 12.25h2" />
        </Svg>
      );
    case "file":
      return (
        <Svg size={size}>
          <path d="M3.5 1.75h6l3 3v9.5h-9z" />
          <path d="M9.5 1.75v3h3M5.75 8.5h4.5M5.75 11h4.5" />
        </Svg>
      );
    case "key":
      return <KeyGlyph size={size} />;
    case "network":
      return (
        <Svg size={size}>
          <path d="M1.75 5.5h11.5M10.5 2.75l2.75 2.75-2.75 2.75" />
          <path d="M14.25 10.5H2.75M5.5 7.75 2.75 10.5l2.75 2.75" />
        </Svg>
      );
    case "service":
    default:
      return (
        <Svg size={size}>
          <rect x="2" y="2.25" width="12" height="4.75" rx="1.3" />
          <rect x="2" y="9" width="12" height="4.75" rx="1.3" />
          <path d="M4.5 4.6h.01M4.5 11.4h.01" strokeWidth="2" />
        </Svg>
      );
  }
}

/** The arrow's head: a chevron pointing right, rotated by CSS for vertical flows. */
export function Chevron() {
  return (
    <svg
      className="dm-diagram-chevron"
      width="9"
      height="12"
      viewBox="0 0 9 12"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.6"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
    >
      <path d="M1.5 1.5 7 6l-5.5 4.5" />
    </svg>
  );
}

/** A small cross, drawn on an arrow that must never happen. */
export function Cross() {
  return (
    <svg
      width="12"
      height="12"
      viewBox="0 0 12 12"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinecap="round"
      aria-hidden="true"
      focusable="false"
    >
      <path d="M2.5 2.5l7 7M9.5 2.5l-7 7" />
    </svg>
  );
}
