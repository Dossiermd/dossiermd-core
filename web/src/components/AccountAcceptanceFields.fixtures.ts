import type { Schemas } from "@/lib/schema";

export const accountPolicy: Schemas["AccountPolicyOut"] = {
  minimum_age: 18,
  terms_version: "2026-10-01",
  privacy_version: "2026-10-02",
  health_consent_version: "2026-10-03",
  age_statement: "I confirm that I am 18 or older.",
  terms_statement: "I agree to the Terms of Service and acknowledge the Privacy Policy.",
  health_consent_statement:
    "I explicitly consent to the operator of this server storing and processing my health data to provide the record-keeping features I choose to use.",
  terms_url: "https://health.example/terms",
  privacy_url: "https://health.example/privacy",
  signup_closed_message: null,
};

export const accountAcceptance = {
  age_confirmed: true,
  terms_accepted: true,
  health_data_consent: true,
  terms_version: "2026-10-01",
  privacy_version: "2026-10-02",
  health_consent_version: "2026-10-03",
  // The hook sends the device's zone; tests run in whatever zone the runner has.
  timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
};
