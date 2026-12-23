import type { ComponentType, ReactNode } from "react";
import type { UnitUsage } from "@/lib/types";

// What the hosted web pages plug into (ADR-0063). The patient web app is public; its hosted pages
// (gift claim, contact, support, the demo entry, feedback and the commercial Settings cards) live
// in a private extension (DM_CLIENT_EXTENSION) and reach it through the `#extension/web` import
// only. In a build without an extension that import resolves to src/ee-stub, which registers
// nothing: the routes are absent (a path falls through to "*") and each slot renders nothing. No
// hosted page is named here.

export interface EeRoute {
  path: string;
  Page: ComponentType;
  /** A feature flag the route sits behind (RequireFlag), when it has one. */
  flag?: string;
}

export interface LoginDemoEntryProps {
  busy: boolean;
  setBusy: (busy: boolean) => void;
  setError: (message: string | null) => void;
  /** An explicit demo attempt: the login route may then stay on screen while signed in. */
  onDemoIntent?: () => void;
}

/** What the hosted billing adds to the core Plan & limits card. */
export interface PlanBillingState {
  /** The server sells plans here and its billing routes answered. */
  available: boolean;
  /** Billing said it is off while the plan summary still claims billing: show no plan name. */
  badgeUnavailable: boolean;
  /** Status line, payment errors, the upgrade offers and "Manage billing", under the plan badge. */
  details: ReactNode;
  /** An upgrade is on offer, so the storage banner may point at it. */
  upgradeOffered: boolean;
}

/** A plan picked before sign-up (a `?plan=` link) and the checkout returns that open Settings → Plan. */
export interface SignupReferralSlot {
  /** The code this sign-up URL carries; null when it carries none. */
  code: (params: URLSearchParams) => string | null;
  /** Keeps the code for the email that signs up. */
  remember: (email: string, code: string) => void;
  /** The sign-up form's notice that a code was applied. */
  Notice: ComponentType;
  /** Rendered once in the signed-in app shell: claims a kept code for the new family. */
  Claim: ComponentType;
}

export interface SignupPlanSlot {
  /** Where a new account lands when this sign-up URL picked a plan; null when it picked none. */
  destination: (params: URLSearchParams) => string | null;
  /** Keeps the sign-up URL's pick across the emailed-code step, or clears it. */
  remember: (email: string, params: URLSearchParams) => void;
  /** The pick remembered for this email, as its destination; consumed once. */
  recall: (email: string) => string | null;
  /** The sign-up form's notice for the picked plan; renders nothing when none was picked. */
  Notice: ComponentType<{ params: URLSearchParams }>;
  /** Whether this Settings URL is a sign-up or checkout landing that opens the Plan section. */
  opensPlan: (params: URLSearchParams) => boolean;
  /** The query keys an explicit Back out of that landing removes. */
  landingParams: string[];
}

export interface EeWeb {
  /** The service runs its own servers and backups for the people who use it, so the app leaves out
   *  advice only someone who runs a server can act on. False without an extension. The phones ask
   *  their chosen server instead (Android `ApiEnv.isManagedService`). */
  managedService: boolean;
  /** Routes outside the signed-in shell (absolute paths). */
  publicRoutes: EeRoute[];
  /** Routes inside the signed-in app shell (relative paths). */
  shellRoutes: EeRoute[];
  /** The in-app feedback dialog, behind the `feedback` flag. */
  FeedbackDialog: ComponentType<{ open: boolean; onOpenChange: (open: boolean) => void }> | null;
  /** The sign-in page's "Open the demo" entry. */
  LoginDemoEntry: ComponentType<LoginDemoEntryProps> | null;
  /** What the sign-in page shows a visitor who is already signed in after a demo attempt. */
  LoginRecordNotice: ComponentType | null;
  /** The commercial cards under Settings → Plan, after the plan summary. */
  SettingsPlanCards: ComponentType | null;
  /** The plan card's billing part. A hook: called once per render of the card. */
  usePlanBilling: () => PlanBillingState;
  /** The storage banner's upgrade link, when the server sells more room. */
  StorageUpgradeLink: ComponentType<{ usage: UnitUsage }> | null;
  /** Sign-up referral capture: the code a referral link carries, kept and claimed after sign-in. */
  signupReferral: SignupReferralSlot | null;
  /** Sends a help article's "Was this helpful?" vote; without it the vote row is not shown. */
  voteHelpArticle: ((slug: string, helpful: boolean) => void) | null;
  /** Plan picks made before sign-up, carried through to Settings → Plan. */
  signupPlan: SignupPlanSlot | null;
  /** A link to the operators' contact form for visitors who are not signed in. */
  ContactLink: ComponentType<{ className?: string; children: ReactNode }> | null;
  /** A link to support for a signed-in person; renders nothing where support is switched off. */
  SupportLink: ComponentType<{ className?: string; children: ReactNode }> | null;
  /** Unread counts for hosted navigation entries, keyed by path. A hook: called once per render. */
  useNavCounts: () => Record<string, number>;
}
