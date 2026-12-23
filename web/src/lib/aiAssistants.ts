// AI assistants (patient MCP connector).
// Copy twin: Android and iOS copy every constant here byte-for-byte. Pure: no API,
// no providers — the page and the consent page format dates themselves.
import type { Schemas } from "./schema";

type Grant = Schemas["McpGrantOut"];
export type McpScope = Grant["scope"];

export const AI_ASSISTANTS_TITLE = "AI assistants";
// "Sign out everywhere" ends sessions only; assistant connections survive it.
export const SIGN_OUT_EVERYWHERE_ASSISTANTS_NOTE =
  "AI assistants stay connected. Disconnect them on the AI assistants page.";
export const AI_ASSISTANTS_INTRO =
  "Let an AI assistant such as Claude or ChatGPT read your family's health records. If you allow it, it can also add readings, doses and calendar entries. It shows you each entry first and adds nothing until you confirm.";
export const AI_ASSISTANTS_LIMITS =
  "Private items are never shared. Cycle, journal, genetics and insurance aren't included in this version.";
// The server's `available` is true when ANY of the login's families may connect.
export const AI_ASSISTANTS_UNAVAILABLE = "AI assistants aren't available for any of your families.";
// A mint targets the active family; its 404 means that family can't connect right now.
export const CREATE_TOKEN_FAMILY_UNAVAILABLE = "AI assistants aren't available for this family.";
export const AI_ASSISTANTS_LOAD_ERROR = "Couldn't load your AI assistants.";

export const OPEN_AI_ASSISTANTS = "Open AI assistants";
export const HOW_TO_CONNECT_HEADING = "How to connect";
export const HELP_LINK_LABEL = "Help: connecting an AI assistant";
export const ENDPOINT_LABEL = "Connection address";
export const CONNECT_HOSTED_HEADING = "Claude or ChatGPT";
export const CONNECT_HOSTED_STEPS =
  "Add a custom connector in Claude or ChatGPT and paste the connection address. You'll sign in to DossierMD and choose what the assistant may do.";
export const CONNECT_LOCAL_HEADING = "Claude Code or Claude Desktop";
export const CONNECT_LOCAL_STEPS = "Create a token below, then copy the setup it shows.";

export const CONNECTIONS_HEADING = "Connected assistants";
export const NO_CONNECTIONS = "No AI assistants are connected.";
export const NEVER_USED = "Never used";
/** `formatted` is the instant already rendered in the account's date/time format. */
export function lastUsedLabel(formatted: string | null): string {
  return formatted ? `Last used ${formatted}` : NEVER_USED;
}
export function expiresLabel(formatted: string): string {
  return `Expires ${formatted}`;
}
export const TOKEN_KIND_LABEL = "Token";
/** A hosted connection is one sign-in; its time tells several of one assistant apart. */
export function signedInLabel(formatted: string): string {
  return `Signed in ${formatted}`;
}

export const CREATE_TOKEN = "Create a token";
export const CREATE_TOKEN_DESCRIPTION =
  "A token lets Claude Code or Claude Desktop on your computer connect to this family's records.";
export const TOKEN_NAME_LABEL = "Name";
export const TOKEN_NAME_HINT = "What will use this token, for example “Claude Code on my laptop”.";
export const ACCESS_LABEL = "Access";
export const ACCESS_READ_HINT = "Can read health records. Recommended.";
export const ACCESS_WRITE_HINT = "Can also add readings, doses and calendar entries, after you confirm each one.";
export const VIEWER_READ_ONLY_NOTE = "You can only view this family's records, so the assistant can only read.";
export const EXPIRY_LABEL = "Expires";
export const EXPIRY_OPTIONS: readonly { value: Schemas["McpTokenCreate"]["expires_in"]; label: string }[] = [
  { value: "30d", label: "After 30 days" },
  { value: "90d", label: "After 90 days (recommended)" },
  { value: "365d", label: "After a year" },
];
export const CREATE_TOKEN_SUBMIT = "Create token";
export const CREATE_TOKEN_FAILED = "Couldn't create the token. Try again.";

export const TOKEN_ONCE_TITLE = "Your new token";
export const TOKEN_ONCE_NOTE = "Copy it now. It is shown only once. Treat it like a password.";
export const TOKEN_LABEL = "Token";
export const CLAUDE_CODE_LABEL = "Claude Code command";
export const CLAUDE_DESKTOP_LABEL = "Claude Desktop config";
export const BRIDGE_PATH = "/path/to/dossiermd_mcp_bridge.py";
export const BRIDGE_PATH_NOTE = `Replace ${BRIDGE_PATH} with where you saved the bridge script.`;
export const TOKEN_DONE = "Done, I've saved it";

export const DISCONNECT = "Disconnect";
export const DISCONNECT_DESCRIPTION =
  "It stops working at once. To use it again, connect it again.";
export const DISCONNECTED = "Disconnected";
export const DISCONNECT_FAILED = "Couldn't disconnect. Try again.";
/** The accessible name of a row's Disconnect button, so several rows can be told apart.
 *  `signedIn` is a hosted connection's formatted sign-in time, null for a token. */
export function disconnectLabel(name: string, signedIn: string | null): string {
  return signedIn ? `${DISCONNECT} ${name}, signed in ${signedIn}` : `${DISCONNECT} ${name}`;
}
export function disconnectDescription(signedIn: string | null): string {
  return signedIn ? `${signedInLabel(signedIn)}. ${DISCONNECT_DESCRIPTION}` : DISCONNECT_DESCRIPTION;
}
export function disconnectTitle(name: string): string {
  return `Disconnect “${name}”?`;
}

export const CONSENT_FAMILY_LABEL = "Family";
export const CONSENT_ACCESS_LABEL = "Access";
export const CONSENT_APPROVE = "Allow";
export const CONSENT_DENY = "Don't allow";
export const CONSENT_EXPIRED = "This sign-in request has expired. Start again from your assistant.";
export const CONSENT_LOAD_ERROR = "Couldn't load this sign-in request.";
export const CONSENT_FAILED = "Couldn't finish connecting. Start again from your assistant.";
export const CONSENT_CHOOSE_FAMILY = "Choose a family";
/** The consent page leads with where the data goes. `client_name` is self-declared; the
 *  redirect host is the only trustworthy identity on the page. */
export function consentDestinationLine(host: string): string {
  return `Your data will go to ${host}`;
}

/** the only places a consent answer may send the browser: `https:`, or `http:` on a
 *  loopback host for a local client. Anything else (`javascript:`, `data:`, a relative path)
 *  would run in, or stay on, this origin with the patient's session. */
export function isAllowedRedirect(raw: string): boolean {
  let url: URL;
  try {
    url = new URL(raw);
  } catch {
    return false;
  }
  if (url.protocol === "https:") return true;
  return url.protocol === "http:" && ["127.0.0.1", "[::1]", "localhost"].includes(url.hostname);
}
/** Shown when this login already has connections whose data goes to the same host. */
export function consentExistingLine(host: string, family: string, count: number): string {
  return `You already have ${count} ${count === 1 ? "connection" : "connections"} to ${host} for ${family}. Allowing this adds another, with its own access. You can disconnect an earlier one on the AI assistants page.`;
}
export function consentTitle(client: string): string {
  return `Connect ${client}?`;
}
export function consentClientHostLine(host: string): string {
  return `Published by ${host}`;
}

export function scopeLabel(scope: McpScope): string {
  return scope === "write" ? "Read and add entries" : "Read only";
}

/** Binding copy (plan Global Constraints): byte-identical on every client. */
export function consentWarning(client: string, family: string, host: string, write: boolean): string {
  const writeClause = write ? " and add entries to" : "";
  return `${client} will be able to read${writeClause} the health records of the people in ${family}. Your data will be sent to ${host}.`;
}

/** A grant's title: the name frozen at consent (hosted) or chosen at mint (token). */
export function grantLabel(grant: Grant): string {
  return grant.name;
}

/** Where a hosted grant's data goes. Null for a token, or when the name already ends with the
 *  host (new grants are named "Claude (claude.ai)"); older grants carry the bare client name. */
export function grantHostLine(grant: Grant): string | null {
  const host = grant.kind === "oauth" ? grant.redirect_host : null;
  if (!host || grant.name.endsWith(`(${host})`)) return null;
  return `Data goes to ${host}`;
}

/** An endpoint the command will name: `https://` and only RFC 3986 URL characters. */
const SAFE_ENDPOINT = /^https:\/\/[A-Za-z0-9._~:/?#[\]@!$&'()*+,;=%-]+$/;
/** A token the command will carry: the server mints URL-safe base64 after a prefix. */
const SAFE_TOKEN = /^[A-Za-z0-9._~-]+$/;

/** POSIX shell single quoting: nothing inside is expanded. */
const shellQuote = (s: string) => `'${s.replace(/'/g, `'\\''`)}'`;

/**
 * Claude Code connects to the endpoint directly with a static header. The person pastes this
 * into a shell, so both values come from the server only after a check, and are single-quoted:
 * null (no command shown) when the endpoint is not a plain https URL or the token has any
 * character outside its alphabet.
 */
export function claudeCodeCommand(endpointUrl: string, token: string): string | null {
  if (!SAFE_ENDPOINT.test(endpointUrl) || !SAFE_TOKEN.test(token)) return null;
  return `claude mcp add --transport http dossiermd ${shellQuote(endpointUrl)} --header ${shellQuote(`Authorization: Bearer ${token}`)}`;
}

/** Claude Desktop runs stdio servers only, so it starts the bridge (integrations/mcp). */
export function claudeDesktopConfig(endpointUrl: string, token: string): string {
  return JSON.stringify({
    mcpServers: {
      dossiermd: {
        command: "python3",
        args: [BRIDGE_PATH],
        env: { DOSSIERMD_MCP_URL: endpointUrl, DOSSIERMD_MCP_TOKEN: token },
      },
    },
  });
}
