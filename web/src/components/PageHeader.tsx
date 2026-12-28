import type { ReactNode } from "react";
import { SectionLabel } from "@/components/ui/section";
import { useRouteHeading } from "@/components/RouteFocus";

export function PageHeader({
  title,
  eyebrow,
  description,
  actions,
}: {
  title: string;
  /** Small uppercase label above the title (the design's section eyebrow). */
  eyebrow?: string;
  description?: string;
  actions?: ReactNode;
}) {
  const heading = useRouteHeading();
  return (
    <div className="mb-6 flex flex-col gap-3 sm:flex-row sm:items-end sm:justify-between">
      {/* The actions keep their own width while the title has room; a long description wraps first. */}
      <div className="sm:grow sm:basis-64">
        {eyebrow && (
          <SectionLabel tone="teal" className="mb-1.5">
            {eyebrow}
          </SectionLabel>
        )}
        <h1 ref={heading} tabIndex={-1} className="font-serif text-[34px] font-medium leading-tight tracking-tight">{title}</h1>
        {description && <p className="mt-2 text-sm text-muted-foreground">{description}</p>}
      </div>
      {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
    </div>
  );
}
