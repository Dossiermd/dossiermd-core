/**
 * A button label that keeps its first word on phones (below the `sm` breakpoint) and hides the rest
 * visually only: the accessible name stays the full phrase ("Add record"). The one pattern behind the
 * person page's Add record / Upload document buttons, so three controls fit one row at 320px.
 * The space sits OUTSIDE the `sr-only` span: inside it, the name computes as "Addrecord".
 */
export function PhoneShortLabel({ short, rest }: { short: string; rest: string }) {
  return (
    <span>
      {short} <span className="max-sm:sr-only">{rest}</span>
    </span>
  );
}
