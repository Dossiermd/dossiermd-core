import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import { Card } from "@/components/ui/card";
import type { Tone } from "@/components/ui/section";
import { cn } from "@/lib/utils";

const TONE_TEXT: Record<Tone, string> = {
  teal: "text-primary",
  sage: "text-sage",
  clay: "text-clay",
  ochre: "text-ochre",
  plum: "text-plum",
  steel: "text-steel",
  muted: "text-muted-foreground",
};

/** A single stat tile (design style): a small tinted icon, a serif value, and a label, with
 *  an optional hint line. When `to` is given the whole tile links with a hover affordance. */
export function StatCard({
  label,
  value,
  icon,
  tone = "teal",
  to,
  hint,
}: {
  label: string;
  value: ReactNode;
  icon?: ReactNode;
  /** Accent colour for the icon (the design tints each tile differently). */
  tone?: Tone;
  to?: string;
  /** Optional small line under the label — e.g. "+2 connected" / "1 overdue". */
  hint?: ReactNode;
}) {
  const card = (
    <Card
      className={cn(
        "h-full p-[18px]",
        to && "transition-colors hover:border-primary/40 hover:bg-accent/40",
      )}
    >
      {icon && <span className={cn("[&_svg]:size-[19px]", TONE_TEXT[tone])}>{icon}</span>}
      <p className="mt-2.5 font-serif text-[28px] font-semibold leading-none tabular-nums">
        {value}
      </p>
      <p className="mt-1.5 truncate text-[12px] font-medium text-muted-foreground">{label}</p>
      {hint != null && <p className="mt-0.5 truncate text-[11px] text-ink-3">{hint}</p>}
    </Card>
  );
  return to ? (
    <Link to={to} className="block h-full">
      {card}
    </Link>
  ) : (
    card
  );
}
