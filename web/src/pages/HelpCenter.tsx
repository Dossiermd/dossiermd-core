import { Suspense } from "react";
import { Link } from "react-router-dom";
import { AppShell } from "@/components/AppShell";
import { useSignupOpen } from "@/components/AccountAcceptanceFields";
import { ErrorBoundary, lazyPage } from "@/components/ErrorBoundary";
import { useRouteHeading } from "@/components/RouteFocus";
import { ThemeToggle } from "@/components/ThemeToggle";
import { API_REFERENCE_CONFIG } from "@/lib/apiReference";
import { eeWeb } from "#extension/web";
import { buttonVariants } from "@/components/ui/button";
import { PageSkeleton } from "@/components/ui/feedback";
import { useOperatorFlag } from "@/lib/featureFlags";
import { NAV_GROUPS } from "@/lib/nav";
import { cn } from "@/lib/utils";
import { useAuth } from "@/providers/AuthProvider";
import { HelpChromeProvider } from "@dossiermd/shared/help/context";
import { BrandMark } from "@dossiermd/shared/brand/BrandMark";

// Every article is one large module: only a visitor to the help center downloads it.
const HelpCenterView = lazyPage(() => import("@dossiermd/shared/help/HelpCenterView").then((m) => m.HelpCenterView));

/**
 * The DossierMD help center — a thin web wrapper around the SHARED <HelpCenterView/>
 * (shared/, also used by the public marketing site). ONE component, two chromes:
 *  • logged in  → rendered INSIDE the app shell (sidebar/header stay), so it feels
 *    integrated rather than a jump to a separate help desk;
 *  • logged out → a standalone, crawlable site (header + footer) anyone can browse.
 * Public route, so it's discoverable by users and search engines either way. The wrapper
 * supplies auth-awareness + vote persistence to the shared view via HelpChromeProvider;
 * appBaseUrl is "" here because the help center lives inside the app (same-app deep links).
 */
/**
 * Which flag gates a given app route, derived from the nav registry so there is no second
 * route→flag mapping to drift. Hub children carry their own flag.
 */
const FLAG_BY_ROUTE = new Map<string, string>(
  NAV_GROUPS.flatMap((g) =>
    g.items.flatMap((item) => [
      ...(item.flag ? ([[item.to, item.flag]] as [string, string][]) : []),
      ...(item.hub ?? []).map((c) => [c.to, c.flag] as [string, string]),
    ]),
  ),
);

export function HelpCenter() {
  const { user } = useAuth();
  // Hide articles ABOUT features this deployment doesn't ship (six ship switched off), so the
  // help center can't advertise a page whose route silently bounces the reader home.
  //
  // Deliberately the RAW operator flag, not the hidden-features composition: a page the user
  // decluttered still deserves its article — following the link lands on FeatureOffPage, which
  // offers to restore it. Only an operator switch means "not in this build".
  //
  // Logged out there are no flags to read (the help center is a public, crawlable route), so
  // no predicate is supplied and every article shows — same as the marketing site.
  const operatorFlag = useOperatorFlag();
  const inner = (
    <HelpChromeProvider
      value={{
        isAuthenticated: !!user,
        onVoteArticle: (slug, helpful) => eeWeb.voteHelpArticle?.(slug, helpful),
        // Votes go to the operators of a hosted service (`#extension/web`): a build without an extension has
        // nowhere to send one, and signed in without the `feedback` flag neither has the hosted
        // one, so the row is not shown. Twins: Android AppRoot / iOS RouteBuilder.
        showArticleVotes: !!eeWeb.voteHelpArticle && (!user || operatorFlag("feedback")),
        appBaseUrl: "",
        apiReference: API_REFERENCE_CONFIG,
        isRouteEnabled: user
          ? (route) => {
              const flag = FLAG_BY_ROUTE.get(route);
              // Twins: Android AppRoot / iOS RouteBuilder. Receiving does not gate owned Inbox history.
              return route === "/inbox" || !flag || operatorFlag(flag);
            }
          : undefined,
      }}
    >
      {user && eeWeb.SupportLink && <eeWeb.SupportLink className={buttonVariants({variant: "outline"})}>Contact support</eeWeb.SupportLink>}
      <RoutedHelpCenterView />
    </HelpChromeProvider>
  );
  if (user) return <AppShell>{inner}</AppShell>;
  return <StandaloneLayout><ErrorBoundary><Suspense fallback={<PageSkeleton />}>{inner}</Suspense></ErrorBoundary></StandaloneLayout>;
}

// The adapter must run beneath AppShell's RouteFocusProvider, not in its parent.
function RoutedHelpCenterView() {
  const headingRef = useRouteHeading();
  return <HelpCenterView headingRef={headingRef} />;
}

/** Standalone chrome for logged-out / crawler visitors. */
function StandaloneLayout({ children }: { children: React.ReactNode }) {
  const signupOpen = useSignupOpen();
  return (
    <div className="min-h-screen bg-background">
      <header className="sticky top-0 z-30 border-b bg-background/80 backdrop-blur">
        <div className="mx-auto flex max-w-6xl items-center justify-between gap-3 px-4 py-3 sm:px-6">
          <Link to="/help" className="flex items-center gap-2.5">
            <BrandMark boxed size={32} />
            <span className="font-semibold tracking-tight">
              Dossier<span className="text-primary">MD</span> Help
            </span>
          </Link>
          <div className="flex items-center gap-1.5">
            <ThemeToggle />
            <Link to="/login" className={cn(buttonVariants({ variant: "ghost", size: "sm" }))}>
              Sign in
            </Link>
            {signupOpen && (
              <Link to="/register" className={cn(buttonVariants({ size: "sm" }))}>
                Create account
              </Link>
            )}
          </div>
        </div>
      </header>
      <main className="mx-auto max-w-6xl px-4 py-8 sm:px-6">{children}</main>
      <footer className="border-t">
        <div className="mx-auto flex max-w-6xl flex-col gap-1 px-4 py-6 text-xs text-muted-foreground sm:px-6">
          <p className="font-medium text-foreground">DossierMD</p>
          <p>Private, encryption-first medical &amp; family-history tracker.</p>
          {eeWeb.ContactLink && <p>
            Need a hand?{" "}
            <eeWeb.ContactLink className="text-primary hover:underline">
              Contact support
            </eeWeb.ContactLink>
          </p>}
        </div>
      </footer>
    </div>
  );
}
