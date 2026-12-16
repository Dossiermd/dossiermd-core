// The feature-flag key prefix for integrations — twin of the backend
// `app/services/integration_registry.py FLAG_PREFIX`. An integration `<key>` is gated by the
// flag `integration_<key>` (all/subset/country targeting via the shared flag engine).
export const INTEGRATION_FLAG_PREFIX = "integration_";

export const integrationFlagKey = (key: string) => `${INTEGRATION_FLAG_PREFIX}${key}`;

// Friendly badges for the integration categories the registry uses.
export const CATEGORY_LABEL: Record<string, string> = {
  wearable: "Wearable",
  cgm: "CGM",
  platform: "Platform",
  import: "Import",
};
