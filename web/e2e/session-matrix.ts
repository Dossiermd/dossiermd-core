/** Reviewed selection gate: a CLI grep cannot quietly remove a required session vector. */
const adapterVectors = [
  "real Secure HttpOnly Strict cookies and no persistent credentials",
  "leader death after commit recovers the durable ID beyond 30 seconds",
  "delivered Set-Cookie with lost body acknowledges the same successor",
  "logout masks PHI before delayed refresh headers arrive",
  "delayed me cannot publish after a sibling boundary",
  "offline logout retries before any silent bootstrap",
  ...["storage", "locks", "channel"].map(which => `missing ${which} fails before any rotation`),
  "history Back after logout shows no PHI after restore or auth-channel eviction",
  "origin and native-mode browser refusals precede credential use",
  "blocked cookie delivery gives guidance and never issues credentials",
  "a frozen tab reconciles the boundary before sending after resume",
  ...["storage", "locks", "channel"].map(which => `mid-session ${which} loss clears rendered PHI`),
  "opposite realm and native cookie mixtures have no resource authority",
  "explicit same-site API preflight permits only the reviewed browser origin",
  "a delayed domain query cannot render or refetch after logout",
  "delayed mutation completion cannot restore PHI or refetch after logout",
];
/** The demo entrance is part of a client extension's build; a core build has none to test. */
export function demoEntranceBuilt(env: Record<string, string | undefined> = process.env): boolean {
  return env.DM_EDITION !== "community" && (env.DM_CLIENT_EXTENSION ?? "").trim() !== "";
}
export function requiredSessionTitles(profile: string, loopback: boolean, demo = demoEntranceBuilt()): string[] {
  if (loopback && profile === "release") throw new Error("Release acceptance requires the full HTTPS matrix");
  if (loopback) return ["[adapter] explicit loopback proxy uses separate development cookies in both realms"];
  const release = [
    ...["user", "admin"].flatMap(realm => [
      `[release] ${realm}: real password and ${realm === "admin" ? "required WebAuthn UV" : "TOTP"} issuance, reload and logout`,
      `[release] ${realm}: final sign-in headers held across logout cannot resurrect identity`,
      `[release] ${realm}: stale logout after a newer explicit sign-in has no cookie writes`,
      `[release] ${realm}: captured finalization epoch fails after a later reservation`,
      `[release] ${realm}: late credential change cannot undo logout and the changed credential signs in explicitly`,
    ]),
    "[release] operator: a fresh UV step-up authorizes exactly one privileged change; cancelling sends nothing",
    ...(demo ? ["[release] patient: both demo entrances protect a live record and explicit demo stays read-only"] : []),
    "[release] patient: real registration keeps recovery in its initiating tab",
    "[release] patient: real passkey completion and enrolled TOTP publish one cookie session",
    ...(demo ? ["[release] patient: independent demo visitors remain read-only when the other signs out"] : []),
  ];
  return [
    ...(profile === "release" ? release : []),
    "simultaneous first-load migration preserves both tabs through reload",
    ...(demo ? [
      "[adapter] patient: a cookie arriving while demo intent waits under the lock preserves the record",
      "[adapter] patient: both demo entrances preserve an unverified cookie identity",
    ] : []),
    ...[0, 1].map(tab => `[adapter] patient: one legacy copy in tab ${tab} adopts without a second reservation`),
    "[adapter] patient: first-cookie crash without a memory candidate requires explicit sign-in",
    "[adapter] patient: delayed SSE ticket never opens a stream after logout",
    "[adapter] patient: unanswered legacy exchange retries its saved operation while memory survives",
    "[adapter] patient: old-bundle access and native browser refresh refuse before one no-cache migration",
    ...["user", "admin"].map(realm => `${realm}: one rotation and one logout across tabs with real cookie headers`),
    ...["user", "admin"].flatMap(realm => adapterVectors.map(vector => `[adapter] ${realm}: ${vector}`)),
  ];
}
export function sessionSelectionIsComplete(titles: string[], profile: string, loopback: boolean, demo = demoEntranceBuilt()): boolean {
  const selected = new Set(titles);
  const required = requiredSessionTitles(profile, loopback, demo);
  return selected.size === titles.length && selected.size === required.length && required.every(title => selected.has(title));
}
