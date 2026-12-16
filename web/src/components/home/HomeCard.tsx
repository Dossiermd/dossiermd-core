import { useId, type ReactNode } from "react";
import { cn } from "@/lib/utils";

/**
 * The home's card: a serif title (with an optional count) and a quiet caption or link on the
 * right. One shell for every card under the dark band, so they can't drift apart.
 */
export function HomeCard({
  title,
  count,
  meta,
  children,
  className,
  id,
  label,
}: {
  title: ReactNode;
  /** Shown beside the title as a small badge when above zero. */
  count?: number;
  /** Right of the title: a caption ("Last 7 days") or a link. */
  meta?: ReactNode;
  children: ReactNode;
  className?: string;
  id?: string;
  /** Accessible name for the section when the title alone isn't it. */
  label?: string;
}) {
  const headingId = useId();
  return (
    <section
      id={id}
      aria-label={label}
      aria-labelledby={label ? undefined : headingId}
      className={cn(
        "scroll-mt-24 rounded-[22px] border border-border bg-card p-5 text-card-foreground shadow-card",
        className,
      )}
    >
      <div className="mb-2 flex flex-wrap items-center justify-between gap-x-3 gap-y-1">
        <h3 id={headingId} className="flex items-center gap-2.5 font-serif text-[20px] font-semibold tracking-tight">
          {title}
          {count != null && count > 0 && (
            <span className="rounded-full bg-muted px-2.5 py-0.5 font-sans text-[12px] font-bold tabular-nums text-foreground/80">
              {count}
            </span>
          )}
        </h3>
        {meta && <div className="text-[13px] font-semibold text-muted-foreground">{meta}</div>}
      </div>
      {children}
    </section>
  );
}
