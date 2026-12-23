import { useState } from "react";
import { safeAuthorizeUrl } from "@/lib/integrations";
import { useQuery } from "@tanstack/react-query";
import { LoadError } from "@/components/ui/feedback";
import { api, ApiError } from "@/lib/api";
import type { Schemas } from "@/lib/schema";
import { deviceTimeZone } from "@/lib/utils";

type Confirmations = Pick<
  Schemas["AccountAcceptanceRequest"],
  "age_confirmed" | "terms_accepted" | "health_data_consent"
>;

const unchecked: Confirmations = {
  age_confirmed: false,
  terms_accepted: false,
  health_data_consent: false,
};

function useAccountPolicyQuery(enabled = true) {
  return useQuery({
    queryKey: ["account-policy"],
    queryFn: api.accountPolicy,
    enabled,
    retry: false,
    staleTime: Infinity,
  });
}

/** False once the server says sign-up is by invitation only, so the self-service "Create an
 *  account" links hide. Open until the policy answers: the default, and a failed read must not
 *  hide the way in. Reads the same cached policy the sign-up form does. */
export function useSignupOpen(): boolean {
  const query = useAccountPolicyQuery();
  return !query.data?.signup_closed_message;
}

/** Shared by every new-account form; existing-account invitation acceptance never loads it. */
export function useAccountAcceptance(enabled = true) {
  // Ticks belong to the exact policy they were given against: if the policy is replaced by
  // any route (a reload, or the cache cleared at a session boundary and re-fetched), the new
  // wording starts unchecked rather than inheriting consent it was never shown with.
  const [ticked, setTicked] = useState<{ policy: string | null; values: Confirmations }>({
    policy: null,
    values: unchecked,
  });
  const query = useAccountPolicyQuery(enabled);
  const policy = enabled && !query.isFetching && !query.isError ? query.data ?? null : null;
  const policyKey = policy ? JSON.stringify(policy) : null;
  const confirmations = policyKey !== null && ticked.policy === policyKey ? ticked.values : unchecked;
  const loadError = enabled && query.isError;

  const reload = () => {
    setTicked({ policy: null, values: unchecked });
    void query.refetch();
  };

  const refreshChangedPolicy = (error: unknown) => {
    if (
      error instanceof ApiError && error.detail && typeof error.detail === "object" &&
      "code" in error.detail && error.detail.code === "account_policy_changed"
    ) {
      reload();
    }
  };

  const acceptance: Schemas["AccountAcceptanceRequest"] | null =
    policy && confirmations.age_confirmed && confirmations.terms_accepted && confirmations.health_data_consent
      ? {
          ...confirmations,
          terms_version: policy.terms_version,
          privacy_version: policy.privacy_version,
          health_consent_version: policy.health_consent_version,
          // A stored birth date is judged on the signer's own calendar day, not UTC's. The
          // DEVICE zone, never the account preference: another person may be signed in on
          // this tab (AcceptInvitePage allows it), and their zone isn't the signer's.
          timezone: deviceTimeZone(),
        }
      : null;

  return {
    policy,
    confirmations,
    setConfirmation: (key: keyof Confirmations, checked: boolean) =>
      setTicked({ policy: policyKey, values: { ...confirmations, [key]: checked } }),
    acceptance,
    loadError,
    retrying: query.isFetching,
    reload,
    refreshChangedPolicy,
  };
}

export function AccountAcceptanceFields({
  state,
  disabled = false,
}: {
  state: ReturnType<typeof useAccountAcceptance>;
  disabled?: boolean;
}) {
  const { policy, confirmations, setConfirmation, loadError, retrying, reload } = state;
  if (!policy) {
    return loadError ? (
      <LoadError
        variant="inline"
        title="Could not load the account terms and consent."
        description="You can create your account once they load."
        onRetry={reload}
        retrying={retrying}
      />
    ) : (
      <p role="status" className="text-sm text-muted-foreground">
        Loading account terms and consent…
      </p>
    );
  }

  const fields: [keyof Confirmations, string][] = [
    ["age_confirmed", policy.age_statement],
    ["terms_accepted", policy.terms_statement],
    ["health_data_consent", policy.health_consent_statement],
  ];
  const termsUrl = policy.terms_url ? safeAuthorizeUrl(policy.terms_url) : null;
  const privacyUrl = policy.privacy_url ? safeAuthorizeUrl(policy.privacy_url) : null;

  return (
    <fieldset className="space-y-3" disabled={disabled}>
      <legend className="mb-3 text-sm font-medium">Before creating your account</legend>
      {fields.map(([key, statement]) => (
        <label key={key} className="flex items-start gap-3 text-sm">
          <input
            type="checkbox"
            required
            checked={confirmations[key]}
            onChange={(event) => setConfirmation(key, event.target.checked)}
            className="mt-0.5 size-4 shrink-0 rounded border-input text-primary focus-visible:ring-2 focus-visible:ring-ring"
          />
          <span>{statement}</span>
        </label>
      ))}
      {/* A server that names no document shows no link: never another operator's. */}
      {/* A server-supplied link opens only as https (the same guard as OAuth links). */}
      {(termsUrl || privacyUrl) && (
        <p className="text-sm">
          {termsUrl && <PolicyLink href={termsUrl}>Terms of Service</PolicyLink>}
          {termsUrl && privacyUrl && " · "}
          {privacyUrl && <PolicyLink href={privacyUrl}>Privacy Policy</PolicyLink>}
        </p>
      )}
      <p className="text-xs text-muted-foreground">
        Terms: {policy.terms_version} · Privacy: {policy.privacy_version} · Health consent: {policy.health_consent_version}
      </p>
    </fieldset>
  );
}

function PolicyLink({ href, children }: { href: string; children: string }) {
  return (
    <a
      href={href}
      target="_blank"
      rel="noopener noreferrer"
      className="font-medium text-primary hover:underline focus-visible:ring-2 focus-visible:ring-ring"
    >
      {children}
    </a>
  );
}

/** The end of Settings: this server's own privacy policy and terms. A document the server
 *  doesn't name has no row, and with neither (or a failed read) there is no group.
 *  Twins: Android ui/SettingsScreen.kt `LegalLinks` ↔ iOS Screens/SettingsScreen.swift `LegalLinks`. */
export function LegalLinks() {
  const policy = useAccountPolicyQuery().data;
  const links = [
    { label: "Privacy policy", href: policy?.privacy_url ? safeAuthorizeUrl(policy.privacy_url) : null },
    { label: "Terms", href: policy?.terms_url ? safeAuthorizeUrl(policy.terms_url) : null },
  ].filter((link) => link.href);
  if (links.length === 0) return null;
  return (
    <section aria-labelledby="legal-heading" className="mt-9">
      <h2 id="legal-heading" className="mb-3 text-lg font-semibold">Legal</h2>
      <div className="space-y-2">
        {links.map(({ label, href }) => (
          <a
            key={label}
            href={href!}
            target="_blank"
            rel="noopener noreferrer"
            className="block rounded-md border border-border p-3 text-primary underline"
          >
            {label}
          </a>
        ))}
      </div>
    </section>
  );
}
