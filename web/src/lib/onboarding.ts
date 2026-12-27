import { useCallback } from "react";
import { api } from "@/lib/api";
import { useUnitRole } from "@/lib/roles";
import type { Me } from "@/lib/types";
import { useAuth } from "@/providers/AuthProvider";

/** The onboarding progress values that persist (any other/absent value = not started). */
export type OnboardingStatus = "done" | "skipped";

/**
 * Canonical onboarding keys — first-run setup, the first steps it leaves on Home, plus the per-page setup flows.
 * These exact strings are a cross-platform twin: they MUST stay byte-for-byte identical to the
 * Android `OnboardingKey` list. The backend merges progress under these keys on `PATCH /me`.
 */
export const ONBOARDING_KEYS = [
  "welcome",
  "nutrition",
  "medications",
  "supplements",
  "measurements",
  "people",
  "records",
  "immunizations",
  "hubs", // Hubs index first run — Android/iOS keys land in their lanes.
  "mfa_prompt", // Home's "Protect your health records" card.
  "first_steps", // Home's first steps after setup (FIRST_STEPS_KEY).
  "health_prompt", // The phone's "Bring in your health data" card; web never shows it.
] as const;
export type OnboardingKey = (typeof ONBOARDING_KEYS)[number];

/**
 * Resolve the stored onboarding status for `key` from the `/me` user object — the single pure
 * source of truth the hooks below (and tests) read. Anything that isn't "done"/"skipped" (incl.
 * an absent key) means "not started".
 */
export function onboardingStatus(
  user: Pick<Me, "onboarding"> | null | undefined,
  key: string,
): OnboardingStatus | undefined {
  const v = user?.onboarding?.[key];
  return v === "done" || v === "skipped" ? v : undefined;
}

/** The signed-in user's stored status for one onboarding key (reactive via `useAuth`). */
export function useOnboardingStatus(key: string): OnboardingStatus | undefined {
  const { user } = useAuth();
  return onboardingStatus(user, key);
}

/**
 * A stable callback that MERGE-marks one onboarding key ("done"/"skipped") through `PATCH /me`
 * then refreshes the session (the realtime `profile` event also syncs the account's other
 * devices). Best-effort — onboarding progress is a convenience, so a failure never surfaces.
 */
export function useMarkOnboarding(): (key: string, value: OnboardingStatus) => Promise<void> {
  const { refreshUser } = useAuth();
  return useCallback(
    async (key: string, value: OnboardingStatus) => {
      try {
        await api.updateProfile({ onboarding: { [key]: value } });
        await refreshUser();
      } catch {
        /* non-blocking */
      }
    },
    [refreshUser],
  );
}

/**
 * Whether a page's first-run setup should show: the caller can edit, the key is unset, and the
 * page has no real data yet. `PageSetup` renders on this; the host page uses the same result to
 * hide its normal empty state so the two are mutually exclusive.
 */
export function useShouldShowSetup(key: string, empty: boolean): boolean {
  const { canEdit } = useUnitRole();
  const status = useOnboardingStatus(key);
  return canEdit && !status && empty;
}
