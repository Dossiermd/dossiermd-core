import type { EeWeb } from "@/lib/eeRegistry";

// The default `#extension/web`: no extension pages. A build with an extension resolves the same
// import to the extension's web/index.tsx instead (vite.config.ts, vitest.config.ts).
export const eeWeb: EeWeb = {
  managedService: false,
  publicRoutes: [],
  shellRoutes: [],
  FeedbackDialog: null,
  LoginDemoEntry: null,
  LoginRecordNotice: null,
  SettingsPlanCards: null,
  usePlanBilling: () => ({ available: false, badgeUnavailable: false, details: null, upgradeOffered: false }),
  StorageUpgradeLink: null,
  signupReferral: null,
  voteHelpArticle: null,
  signupPlan: null,
  ContactLink: null,
  SupportLink: null,
  useNavCounts: () => ({}),
};
