// Twins: Android ui/Pairing.kt ↔ iOS Screens/Pairing.swift ↔ server
// app/services/connection_codes.py. Conformance: tests/fixtures/connection_codes_v1.json.
// Discovery authorizes a request only. It carries no membership or record access.
const PAIR_PREFIX = "dossiermd:connect:v1:";

export const CONNECTION_COPY = {
  "create": "Create code",
  "share": "Share this code with a relative. It lets them request a connection. You still choose whether to accept.",
  "revisit": "Create a new code to share. Earlier codes will stop working.",
  "replace": "Replace code",
  "replaceEffect": "Replacing this code stops the earlier code working immediately. Existing connections and requests stay in place.",
  "stop": "Stop sharing this code",
  "stopEffect": "This code will stop working immediately. Existing connections and requests stay in place.",
  "expires": "Expires {date/time}",
  "invalid": "That connection code is invalid or has expired. Ask your relative for a new one.",
  "upgrade": "Update DossierMD, then ask your relative for a new connection code. Family IDs can no longer be used to request a connection.",
  "scanAlternative": "You can also type or paste the connection code.",
  "unknownMint": "The code may have been created, but could not be shown. Create a new code to share; the earlier code will stop working."
} as const;

export function pairingQrValue(code: string): string {
  return `${PAIR_PREFIX}${code}`;
}

export function parsePairingCode(raw: string): string | null {
  if (raw.length > 256 || /[^\x00-\x7f]/.test(raw)) return null;
  let body = raw.replace(/^ +| +$/g, "");
  if (body.startsWith(PAIR_PREFIX)) body = body.slice(PAIR_PREFIX.length);
  body = body.toUpperCase().replace(/[- ]/g, "").replace(/O/g, "0").replace(/[IL]/g, "1");
  if (!/^DC1[0123456789ABCDEFGHJKMNPQRSTVWXYZ]{20}$/.test(body)) return null;
  return `DC1-${body.slice(3).match(/.{4}/g)!.join("-")}`;
}
