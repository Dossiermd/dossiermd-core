import type { ReactNode } from "react";
import { cn } from "@/lib/utils";

/**
 * A hairline-divided row of figures — the editorial "index" used in the training hero and
 * summary bands (Volume · Sets · Sessions · Streak …). One shared component; `tone="dark"`
 * for the ink hero, `"light"` on paper surfaces.
 */
export function StatIndex({
  items,
  tone = "light",
  className,
}: {
  items: { label: string; value: ReactNode }[];
  tone?: "light" | "dark";
  className?: string;
}) {
  const dark = tone === "dark";
  return (
    <dl className={cn("flex flex-wrap gap-y-3", className)}>
      {items.map((it, i) => (
        <div
          key={it.label}
          className={cn(
            "px-4 first:pl-0",
            i > 0 && (dark ? "border-l border-white/15" : "border-l border-border"),
          )}
        >
          <dd className={cn("text-lg font-semibold tabular-nums", dark && "text-white")}>
            {it.value}
          </dd>
          <dt
            className={cn(
              "mt-1 text-[10px] font-semibold uppercase tracking-wide",
              dark ? "text-white/55" : "text-muted-foreground",
            )}
          >
            {it.label}
          </dt>
        </div>
      ))}
    </dl>
  );
}
