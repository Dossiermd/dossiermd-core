import { Check } from "lucide-react";
import { Link } from "react-router-dom";
import type { StarterStep } from "@/components/GettingStartedWizard";
import { useRouteHeading } from "@/components/RouteFocus";
import { cn } from "@/lib/utils";

/**
 * Day one: a brand-new account has nothing for the home to judge or draw, so the dark band says
 * what to do first instead — the SAME starter steps and progress as the getting-started wizard
 * (`buildStarterSteps`), with Get started reopening that wizard.
 */
export function GettingStartedPanel({
  firstName,
  steps,
  onStart,
  onDismiss,
}: {
  firstName: string;
  steps: StarterStep[];
  onStart: () => void;
  onDismiss: () => void;
}) {
  const routeHeading = useRouteHeading();
  const done = steps.filter((s) => s.done).length;
  return (
    <div className="grid gap-6 p-3 sm:p-5 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.1fr)]">
      <div className="flex flex-col gap-4">
        <p className="text-[11.5px] font-bold uppercase tracking-[0.14em] text-muted-foreground">Getting started</p>
        <h1 ref={routeHeading} tabIndex={-1} className="font-serif text-[40px] font-semibold leading-[1.02] tracking-tight">Welcome, {firstName}.</h1>
        <p className="max-w-[460px] text-[16px] leading-relaxed text-foreground/85">
          A few quick things to set up your space. Everything you add is encrypted before it’s stored.
        </p>
        <div>
          <p className="text-[13px] font-semibold text-muted-foreground">
            {done} of {steps.length} steps done
          </p>
          <div
            role="progressbar"
            aria-label="Setup progress"
            aria-valuemin={0}
            aria-valuemax={steps.length}
            aria-valuenow={done}
            className="mt-2 h-2 max-w-[320px] overflow-hidden rounded-full bg-muted"
          >
            <div className="h-full rounded-full bg-primary" style={{ width: `${(done / steps.length) * 100}%` }} />
          </div>
        </div>
        <div className="flex flex-wrap gap-2">
          <button
            type="button"
            onClick={onStart}
            className="min-h-[44px] rounded-xl bg-primary px-5 text-[14px] font-bold text-primary-foreground hover:bg-primary/90"
          >
            Get started
          </button>
          <button
            type="button"
            onClick={onDismiss}
            className="min-h-[44px] rounded-xl border border-border px-5 text-[14px] font-semibold hover:bg-muted/50"
          >
            Dismiss
          </button>
        </div>
      </div>
      <ol className="flex flex-col gap-1.5 rounded-[22px] bg-card p-3">
        {steps.map((s) => (
          <li key={s.key} className="flex items-center gap-3 rounded-xl px-3 py-2.5">
            <span
              aria-hidden="true"
              className={cn(
                "flex size-8 shrink-0 items-center justify-center rounded-full [&_svg]:size-4",
                s.done ? "bg-sage text-background" : "bg-muted text-muted-foreground",
              )}
            >
              {s.done ? <Check strokeWidth={3} /> : s.icon}
            </span>
            <div className="min-w-0 flex-1">
              <p className={cn("text-[14px] font-semibold", s.done && "text-muted-foreground line-through")}>
                {s.title}
              </p>
              <p className="text-[12.5px] leading-snug text-muted-foreground">{s.description}</p>
            </div>
            {!s.done && (
              <Link to={s.to} className="shrink-0 text-[13px] font-semibold text-primary hover:underline">
                {s.cta}
              </Link>
            )}
          </li>
        ))}
      </ol>
    </div>
  );
}
