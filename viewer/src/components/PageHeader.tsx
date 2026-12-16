/**
 * The one page heading every section wears — title, an optional line of context, and an
 * optional way back up.
 *
 * Small on purpose: five sections landing on five slightly different headings is exactly the
 * drift the "one concept, one component" rule exists to stop, and a reader moving between
 * Measurements, Labs and Documents should feel one app, not three.
 */
import { ChevronLeft } from "lucide-react";
import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import { useRouteHeading } from "~/shell/RouteFocus";

export function PageHeader({
  title,
  subtitle,
  back,
  actions,
}: {
  title: string;
  subtitle?: ReactNode;
  /** Where "back" goes, and what it is called. Omitted on an index page. */
  back?: { to: string; label: string };
  actions?: ReactNode;
}) {
  // The route's own heading: navigation lands here, and a dialog whose launcher is
  // gone falls back to it. Programmatic focus only (tabIndex -1).
  const headingRef = useRouteHeading();
  return (
    <header className="mb-6">
      {back && (
        <Link
          to={back.to}
          data-standalone-target
          className="mb-2 inline-flex items-center gap-1 text-xs font-medium text-muted-foreground transition-colors hover:text-foreground"
        >
          <ChevronLeft className="size-3.5" aria-hidden />
          {back.label}
        </Link>
      )}
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <h1 ref={headingRef} tabIndex={-1} className="font-serif text-2xl font-semibold tracking-tight">{title}</h1>
          {subtitle && <p className="mt-1 text-sm text-muted-foreground">{subtitle}</p>}
        </div>
        {actions}
      </div>
    </header>
  );
}
