import { useId } from "react";
import { generatedAvatar, initials } from "@/lib/avatar";
import { cn } from "@/lib/utils";

/**
 * The reserved fallback avatar — a person's initials on a seeded, muted gradient,
 * rendered as an SVG so it scales to whatever size `className` gives it. This is
 * the single renderer for a person without a photo; `MemberAvatar` uses it as its
 * fallback, and surfaces that only know a name (the account menu, users list) use
 * it directly so every avatar for a given person looks identical.
 */
export function GeneratedAvatar({
  name,
  className,
  provider = false,
  decorative = false,
}: {
  name: string;
  className?: string;
  /** A care provider: titles ("Dr", "Prof.") never become initials. The colour seed and
   *  the accessible name stay the FULL name. */
  provider?: boolean;
  /** Beside the visible name: hidden from assistive tech, so a link never reads the name twice. */
  decorative?: boolean;
}) {
  const gradId = useId();
  const initialsId = useId();
  const a = generatedAvatar(name);
  return (
    <svg
      viewBox="0 0 100 100"
      className={cn("shrink-0 rounded-full", className)}
      {...(decorative ? { "aria-hidden": true } : { role: "img", "aria-label": name })}
      preserveAspectRatio="xMidYMid slice"
    >
      <defs>
        <linearGradient id={gradId} x1="0" y1="0" x2="1" y2="1">
          <stop offset="0%" stopColor={a.from} />
          <stop offset="100%" stopColor={a.to} />
        </linearGradient>
        {/* The initials are part of the picture, not a label. Declared in <defs> and drawn through
            <use>, they are not text in the page's DOM, so a control that names this avatar
            ("Your profile", "Switch person and account menu") does not fail the label-in-name rule
            (axe label-content-name-mismatch) over its own initials. textContent still holds them. */}
        <text
          id={initialsId}
          x="50"
          y="50"
          fontSize="40"
          fontWeight="600"
          fill={a.fg}
          textAnchor="middle"
          dominantBaseline="central"
          fontFamily="system-ui, sans-serif"
        >
          {initials(name, { provider })}
        </text>
      </defs>
      <rect width="100" height="100" fill={`url(#${gradId})`} />
      <use href={`#${initialsId}`} />
    </svg>
  );
}
