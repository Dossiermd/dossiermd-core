import { createContext, useContext } from "react";
import type { ApiReferenceOptions } from "../ui/api-reference-link";

/**
 * Injected chrome/behaviour for the shared Help Center so it renders in BOTH the patient
 * app (web/, signed-in inside AppShell or public standalone) and the public marketing
 * site without depending on either app's auth provider or API client. Each app
 * wraps <HelpCenterView/> in a <HelpChromeProvider value={…}>.
 */
export interface HelpChrome {
  /** Is the reader signed in? Drives HelpAction's sign-up-vs-navigate behaviour. */
  isAuthenticated: boolean;
  /** Trusted reference destination; omitted by marketing Help for the static default. */
  apiReference?: ApiReferenceOptions;
  /** Record a helpful/unhelpful vote. web wires this to its API; the site omits it. */
  onVoteArticle?: (slug: string, helpful: boolean) => void;
  /** Show the "Was this helpful?" row. Default true; the app turns it off for a signed-in
   *  reader when the server takes no votes (the `feedback` flag is off). */
  showArticleVotes?: boolean;
  /**
   * Prefix for in-app deep links (HelpLink / HelpAction targets). Empty on web — the help
   * center lives inside the app, so `<Link>` navigation is same-app. On the marketing site
   * set it to the app origin (e.g. "https://app.dossiermd.example") so those links open the
   * real app via a plain <a href>.
   */
  appBaseUrl?: string;
  /**
   * Is the app feature an article is ABOUT actually available to this reader? Used to hide
   * articles for features the deployment doesn't ship (six ship switched off — see
   * `app/services/feature_flags.py` `KNOWN_FLAGS`), so the help center can't advertise a page
   * that would silently bounce the reader home.
   *
   * Takes the article's `appRoute` because the route→flag mapping is the HOST's business —
   * the shared package deliberately knows nothing about flag keys or nav registries.
   * Omit it (the marketing site does) to show every article.
   */
  isRouteEnabled?: (appRoute: string) => boolean;
}

const HelpChromeContext = createContext<HelpChrome>({ isAuthenticated: false });

export const HelpChromeProvider = HelpChromeContext.Provider;

export function useHelpChrome(): HelpChrome {
  return useContext(HelpChromeContext);
}

/**
 * Predicate for "should this article be shown at all". An article with no `appRoute` is
 * general guidance and always shows; one about a switched-off feature is hidden everywhere
 * the registry is read (landing, category counts, search, related, direct URL).
 */
export function useArticleVisible(): (article: { appRoute?: string }) => boolean {
  const { isRouteEnabled } = useHelpChrome();
  return (article) => !article.appRoute || (isRouteEnabled?.(article.appRoute) ?? true);
}
