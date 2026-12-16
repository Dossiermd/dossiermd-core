import { ArrowRight, Check, CircleDashed, Clock, Info, Lightbulb, Minus, TriangleAlert } from "lucide-react";
import type { ReactNode } from "react";
import { Link, useNavigate } from "react-router-dom";
import { Button, buttonVariants } from "../ui/button";
import { THead, TBody, TR, TH, TD } from "../ui/table";
import { cn } from "../lib/cn";
import { useHelpChrome } from "./context";
import { ApiReferenceLink } from "../ui/api-reference-link";

/** Curated Help only: generated prose never controls this destination. */
export function ApiHelpReference() {
  const { apiReference } = useHelpChrome();
  return <ApiReferenceLink {...apiReference} />;
}

const LINK_CLS =
  "inline-flex items-center gap-0.5 font-medium text-primary underline-offset-2 hover:underline";

/** A link to another help ARTICLE stays on the CURRENT host (the help center exists on both
 *  the app and the marketing site); only app-FEATURE deep links jump to the app origin. */
const isHelpArticleLink = (to: string) => to === "/help" || to.startsWith("/help/");

/**
 * An inline "deep link" from a help article. To an app FEATURE (/documents, /exercise, …) it's
 * a same-app <Link> inside the app, or an <a href> to the app origin on the marketing site. To
 * ANOTHER help article (/help/…) it stays a same-host <Link> on whichever host is rendering —
 * so a help→help link never bounces the public reader over to the authenticated app.
 */
export function HelpLink({ to, children }: { to: string; children: ReactNode }) {
  const { appBaseUrl } = useHelpChrome();
  const inner = (
    <>
      {children}
      <ArrowRight className="size-3.5" />
    </>
  );
  if (appBaseUrl && !isHelpArticleLink(to)) {
    return (
      <a href={appBaseUrl + to} className={LINK_CLS}>
        {inner}
      </a>
    );
  }
  return (
    <Link to={to} className={LINK_CLS}>
      {inner}
    </Link>
  );
}

/**
 * A prominent "hand-holding" action button embedded in an article. When signed in it jumps
 * into the app and (via the `?do=<intent>` param) can auto-open the relevant flow — e.g. the
 * add-person dialog. When signed out it points at sign-up (same-app on web, the app origin
 * from a separate site), so the article still helps a new visitor.
 */
export function HelpAction({
  to,
  intent,
  children,
  variant = "default",
}: {
  to: string;
  intent?: string;
  children: ReactNode;
  variant?: "default" | "outline";
}) {
  const { isAuthenticated, appBaseUrl } = useHelpChrome();
  const navigate = useNavigate();
  const target = intent ? `${to}${to.includes("?") ? "&" : "?"}do=${intent}` : to;
  if (!isAuthenticated) {
    if (appBaseUrl) {
      return (
        <a href={`${appBaseUrl}/register`} className={cn(buttonVariants({ variant }))}>
          {children}
        </a>
      );
    }
    return (
      <Link to="/register" className={cn(buttonVariants({ variant }))}>
        {children}
      </Link>
    );
  }
  return (
    <Button variant={variant} onClick={() => navigate(target)}>
      {children}
    </Button>
  );
}

/** A row of action buttons / links under a step. */
export function ActionRow({ children }: { children: ReactNode }) {
  return <div className="my-3 flex flex-wrap items-center gap-2">{children}</div>;
}

type CalloutKind = "tip" | "note" | "warning";
const CALLOUT: Record<CalloutKind, { icon: typeof Info; cls: string }> = {
  tip: { icon: Lightbulb, cls: "border-success/30 bg-success/10 text-foreground" },
  note: { icon: Info, cls: "border-primary/30 bg-primary/10 text-foreground" },
  warning: { icon: TriangleAlert, cls: "border-amber-500/30 bg-amber-500/10 text-foreground" },
};

/** A highlighted tip / note / warning box for an article. */
export function Callout({ kind = "note", children }: { kind?: CalloutKind; children: ReactNode }) {
  const { icon: Icon, cls } = CALLOUT[kind];
  return (
    <div className={cn("my-4 flex gap-2.5 rounded-md border p-3 text-sm", cls)}>
      <Icon className="mt-0.5 size-4 shrink-0" />
      <div className="min-w-0 [&>p]:m-0">{children}</div>
    </div>
  );
}

/** A numbered list of steps. Pass an array of nodes. */
export function Steps({ children }: { children: ReactNode[] }) {
  return (
    <ol className="my-4 space-y-3">
      {children.map((step, i) => (
        // eslint-disable-next-line react/no-array-index-key
        <li key={i} className="flex gap-3">
          <span className="flex size-6 shrink-0 items-center justify-center rounded-full bg-primary/10 text-xs font-semibold text-primary">
            {i + 1}
          </span>
          <div className="min-w-0 flex-1 pt-0.5 [&>p]:m-0">{step}</div>
        </li>
      ))}
    </ol>
  );
}

// --- Integration support matrix ---------------------------------------------

export type Support = "yes" | "partial" | "planned" | "no";

export interface IntegrationRow {
  name: string;
  web: Support;
  android: Support;
  ios: Support;
  notes?: string;
}

function Cell({ s }: { s: Support }) {
  if (s === "yes")
    return <Check className="mx-auto size-4 text-success" aria-label="Supported" />;
  if (s === "partial")
    return <CircleDashed className="mx-auto size-4 text-amber-500" aria-label="Partial" />;
  if (s === "planned")
    return <Clock className="mx-auto size-4 text-muted-foreground" aria-label="Planned" />;
  return <Minus className="mx-auto size-4 text-muted-foreground/50" aria-label="Not supported" />;
}

/** The integrations support matrix — which data sources work on which surface. */
export function IntegrationMatrix({ rows }: { rows: IntegrationRow[] }) {
  return (
    <div className="my-4 overflow-x-auto rounded-md border">
      <table className="w-full min-w-[34rem] text-sm">
        <THead>
          <tr>
            <TH className="font-semibold">Integration</TH>
            <TH align="center" className="font-semibold">Web</TH>
            <TH align="center" className="font-semibold">Android</TH>
            <TH align="center" className="font-semibold">iOS</TH>
            <TH className="font-semibold">Notes</TH>
          </tr>
        </THead>
        <TBody>
          {rows.map((r) => (
            <TR key={r.name} className="align-top">
              <TD className="font-medium">{r.name}</TD>
              <TD align="center">
                <Cell s={r.web} />
              </TD>
              <TD align="center">
                <Cell s={r.android} />
              </TD>
              <TD align="center">
                <Cell s={r.ios} />
              </TD>
              <TD className="text-xs text-muted-foreground">{r.notes}</TD>
            </TR>
          ))}
        </TBody>
      </table>
      <div className="flex flex-wrap gap-x-4 gap-y-1 border-t bg-muted/20 px-3 py-2 text-xs text-muted-foreground">
        <span className="inline-flex items-center gap-1">
          <Check className="size-3.5 text-success" /> Supported
        </span>
        <span className="inline-flex items-center gap-1">
          <CircleDashed className="size-3.5 text-amber-500" /> Partial
        </span>
        <span className="inline-flex items-center gap-1">
          <Clock className="size-3.5" /> Planned
        </span>
        <span className="inline-flex items-center gap-1">
          <Minus className="size-3.5" /> Not yet
        </span>
      </div>
    </div>
  );
}
