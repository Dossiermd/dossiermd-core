/**
 * The start-up checks a self-hoster can hit, re-implemented so the lab can run them in the
 * browser. The authority is the server: `Settings` and `validate_for_production` in
 * app/config.py, the API's lifespan in app/main.py, the worker's start-up in
 * app/worker/main.py and the key service's own checks in kms/main.py.
 *
 * Each finding names the setting the server's own message names first. That is the contract
 * the shared fixture (cases.json) pins in two suites: checks.test.ts runs these rules and
 * tests/test_devdocs_playground_config.py runs the real code, and both must name the same
 * settings. The server stops at its first failing round (loading the settings, the production
 * check, the probe-token check, the master key; the key service stops at its first problem),
 * so each part here reports only its first failing round too.
 *
 * A finding never contains a setting's value.
 */
import { privateAddressError } from "../../generator/generator";
import COMPOSE from "./compose.json";
import DEFAULTS from "./defaults.json";
import FIELDS from "./fields.json";
import { urlPort, urlsplit } from "./urls";

export type Run = "compose" | "compose-local" | "direct";
export type Component = "api" | "worker" | "kms";
export type Env = Record<string, string>;

export interface Finding {
  component: Component;
  /** The setting the server's message names first. */
  setting: string;
  /** What to change in the .env file, when that differs from `setting` (Compose maps it). */
  fileSetting?: string;
  reason: string;
  fix: string;
}

export interface Note {
  tone: "warn" | "info";
  setting?: string;
  text: string;
}

export interface ConsoleVerdict {
  ok: boolean;
  problems: { setting: string; reason: string }[];
}

export interface Report {
  /** DM_ENVIRONMENT as the API sees it. */
  environment: string;
  components: Component[];
  findings: Finding[];
  /** The settings the server would name, sorted: what the fixture pins. */
  refusals: string[];
  notes: Note[];
  /** Whether operator sign-in would work. Null when the API cannot load its settings. */
  console: ConsoleVerdict | null;
}

type Field =
  | { type: "bool" | "int" | "float" | "uuid" | "json_list"; emptyOk?: boolean }
  | { type: "literal"; options: string[]; emptyOk?: boolean }
  | { type: "str"; min?: number; max?: number; emptyOk?: boolean };

const FIELD_TABLE = FIELDS as Record<string, Field>;
const DEFAULT_TABLE = DEFAULTS as Record<string, unknown>;
const COMPOSE_TABLE = COMPOSE as {
  services: Record<Component, Record<string, string>>;
  localKeyOverride: Record<"api" | "worker", Record<string, string>>;
};

const GENERATE_TOKEN = 'python3 -c "import secrets;print(secrets.token_urlsafe(48))"';
const GENERATE_KEY = 'python3 -c "import os,base64;print(base64.b64encode(os.urandom(32)).decode())"';
const GENERATE_UUID = 'python3 -c "import uuid;print(uuid.uuid4())"';
// app/config.py PUBLISHED_JWT_SECRET: in every copy of the source, so refused everywhere.
const PUBLISHED_JWT_SECRET = "dev-only-change-me";

// --- what each container sees -----------------------------------------------------------------

/**
 * Compose's `${VAR:-default}` (an unset or empty VAR takes the default), `${VAR}` and
 * `${VAR:?message}` (required: Compose refuses to start without it, so it reads as empty here
 * and the component's own check names it).
 */
export function interpolate(template: string, env: Env): string {
  return template.replace(/\$\{([A-Za-z_][A-Za-z0-9_]*)(:([-?])([^}]*))?\}/g, (_m, name: string, _op?: string, kind?: string, value?: string) => {
    const set = env[name] ?? "";
    return kind === "-" ? set || (value ?? "") : set;
  });
}

/**
 * The environment each part of the installation runs with. Under Compose the API and the
 * worker load the whole .env, then their `environment:` block in docker-compose.yml wins; the
 * key service gets only its own block. Without Compose the API reads the file as it is.
 */
export function componentEnvs(file: Env, run: Run): Partial<Record<Component, Env>> {
  if (run === "direct") return { api: { ...file } };
  const out: Partial<Record<Component, Env>> = {};
  for (const service of ["api", "worker"] as const) {
    const block = { ...COMPOSE_TABLE.services[service], ...(run === "compose-local" ? COMPOSE_TABLE.localKeyOverride[service] : {}) };
    const env = { ...file };
    for (const [k, v] of Object.entries(block)) env[k] = interpolate(v, file);
    out[service] = env;
  }
  if (run === "compose") {
    out.kms = Object.fromEntries(Object.entries(COMPOSE_TABLE.services.kms).map(([k, v]) => [k, interpolate(v, file)]));
  }
  return out;
}

/**
 * The settings Compose sets on the API whatever .env says for them: a fixed value, or one built
 * around another variable (DM_DATABASE_URL takes only its password from .env).
 */
export function composeFixed(run: Run): Record<string, string> {
  if (run === "direct") return {};
  const block = { ...COMPOSE_TABLE.services.api, ...(run === "compose-local" ? COMPOSE_TABLE.localKeyOverride.api : {}) };
  return Object.fromEntries(Object.entries(block).filter(([, v]) => !/^\$\{[^}]*\}$/.test(v)));
}

// --- value parsing, as pydantic does it ---------------------------------------------------------

const TRUE = new Set(["1", "on", "t", "true", "y", "yes"]);
const FALSE = new Set(["0", "off", "f", "false", "n", "no"]);

export function parseBool(raw: string): boolean | undefined {
  const v = raw.toLowerCase();
  return TRUE.has(v) ? true : FALSE.has(v) ? false : undefined;
}

export function parseInt10(raw: string): number | undefined {
  const v = raw.trim();
  return /^[+-]?\d+(_\d+)*(\.0+)?$/.test(v) ? Number(v.replace(/_/g, "").replace(/\.0+$/, "")) : undefined;
}

function isFloat(raw: string): boolean {
  const v = raw.trim();
  return (
    /^[+-]?(\d+(_\d+)*(\.(\d+(_\d+)*)?)?|\.\d+(_\d+)*)(e[+-]?\d+(_\d+)*)?$/i.test(v) || /^[+-]?(inf|infinity|nan)$/i.test(v)
  );
}

// Hex digits in either case; the urn:uuid: prefix only in lower case (the server refuses URN:UUID:).
const HYPHENATED = "[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}";
const UUID_FORMS = new RegExp(`^(?:[0-9a-fA-F]{32}|${HYPHENATED}|\\{${HYPHENATED}\\}|urn:uuid:${HYPHENATED})$`);

/** A UUID as pydantic reads it from text: its 32 hex digits, or undefined. */
export function parseUuid(raw: string): string | undefined {
  if (!UUID_FORMS.test(raw)) return undefined;
  return raw.replace(/^urn:uuid:/, "").replace(/[{}-]/g, "").toLowerCase();
}

/** Python's uuid.UUID(), which the key service uses for canary ids: more forgiving. */
function isPythonUuid(raw: string): boolean {
  const hex = raw.replace(/urn:/gi, "").replace(/uuid:/gi, "").replace(/^\{+|\}+$/g, "").replace(/-/g, "");
  return /^[0-9a-f]{32}$/i.test(hex);
}

/** Python's int() of a string. */
function pyInt(raw: string): number | undefined {
  const v = raw.trim();
  return /^[+-]?\d+(_\d+)*$/.test(v) ? Number(v.replace(/_/g, "")) : undefined;
}

/**
 * Python's non-validating base64.b64decode, then bytes.fromhex: the length of the decoded
 * key, or undefined when neither decodes.
 */
export function decodedKeyLength(raw: string): number | undefined {
  const b64 = raw.replace(/[^A-Za-z0-9+/=]/g, "");
  const data = b64.replace(/=+$/, "");
  const pad = b64.length - data.length;
  if (!data.includes("=")) {
    const rem = data.length % 4;
    const ok = rem === 0 || (rem === 2 && pad >= 2) || (rem === 3 && pad >= 1);
    if (ok) {
      const len = Math.floor((data.length * 3) / 4);
      if (len === 32) return len;
      const hex = raw.replace(/\s/g, "");
      if (/^([0-9a-f]{2})*$/i.test(hex)) return hex.length / 2;
      return len;
    }
  }
  const hex = raw.replace(/\s/g, "");
  return /^([0-9a-f]{2})*$/i.test(hex) ? hex.length / 2 : undefined;
}

/** The 32 key bytes for a value decodedKeyLength accepts (base64 first, then hex), else undefined. */
function decodedKey(raw: string): Uint8Array | undefined {
  if (decodedKeyLength(raw) !== 32) return undefined;
  const data = raw.replace(/[^A-Za-z0-9+/=]/g, "").replace(/=+$/, "");
  if (!data.includes("=") && Math.floor((data.length * 3) / 4) === 32) {
    const bin = atob(data + "=".repeat((4 - (data.length % 4)) % 4));
    return Uint8Array.from(bin, (c) => c.charCodeAt(0));
  }
  const hex = raw.replace(/\s/g, "");
  return Uint8Array.from(hex.match(/../g) ?? [], (h) => parseInt(h, 16));
}

/**
 * Twin of app/config.py MIN_DISTINCT_KEY_BYTES and kms/main.py: a 32-byte key with fewer than 8
 * distinct byte values (all zeros, one repeated byte, a short pattern) is refused in every
 * environment. A random key falls below it with probability under 2^-120.
 */
export function degenerateKey(raw: string): boolean {
  const key = decodedKey(raw.trim());
  return key !== undefined && new Set(key).size < 8;
}

/**
 * Twin of app/config.py `_jwt_secret_entropy_bytes`: a hex string counts its decoded bytes, and so
 * does a padded base64 string (standard or URL-safe alphabet); anything else counts its raw bytes.
 * Fewer than 8 distinct values, raw or decoded, counts as nothing.
 */
export function jwtSecretEntropyBytes(secret: string): number {
  const raw = secret.trim();
  let value: Uint8Array = new TextEncoder().encode(raw);
  if (raw.length % 2 === 0 && /^[0-9a-fA-F]+$/.test(raw)) {
    value = Uint8Array.from(raw.match(/../g) ?? [], (h) => parseInt(h, 16));
  } else if (raw.length % 4 === 0) {
    const b64 = raw.replace(/-/g, "+").replace(/_/g, "/");
    if (/^[A-Za-z0-9+/]*={0,2}$/.test(b64)) {
      try {
        value = Uint8Array.from(atob(b64), (c) => c.charCodeAt(0));
      } catch {
        // Not base64 after all: keep the raw bytes.
      }
    }
  }
  if (new Set(raw).size < 8 || new Set(value).size < 8) return 0;
  return value.length;
}

/** Twin of app/config.py: urlsplit(DM_DATABASE_URL).password, undecoded. */
function databasePassword(url: string): string | undefined {
  const userinfo = /^[^:/?#]*:\/\/([^/?#]*)@/.exec(url.trim())?.[1];
  if (userinfo === undefined) return undefined;
  const colon = userinfo.indexOf(":");
  return colon < 0 ? undefined : userinfo.slice(colon + 1);
}

// --- a typed view of one container's environment ------------------------------------------------

class View {
  readonly env: Env;
  constructor(env: Env) {
    this.env = {};
    for (const [k, v] of Object.entries(env)) this.env[k.toUpperCase()] = v;
  }
  has(key: string): boolean {
    return key in this.env;
  }
  str(key: string): string {
    if (this.has(key)) return this.env[key];
    const d = DEFAULT_TABLE[key];
    return typeof d === "string" ? d : "";
  }
  opt(key: string): string | null {
    if (this.has(key)) return this.env[key];
    const d = DEFAULT_TABLE[key];
    return typeof d === "string" ? d : null;
  }
  bool(key: string): boolean {
    return this.has(key) ? parseBool(this.env[key]) === true : DEFAULT_TABLE[key] === true;
  }
  int(key: string): number {
    return this.has(key) ? (parseInt10(this.env[key]) ?? 0) : Number(DEFAULT_TABLE[key] ?? 0);
  }
  list(key: string): string[] {
    if (!this.has(key)) return (DEFAULT_TABLE[key] as string[] | undefined) ?? [];
    try {
      return JSON.parse(this.env[key]) as string[];
    } catch {
      return [];
    }
  }
  get environment(): string {
    return this.str("DM_ENVIRONMENT");
  }
  get development(): boolean {
    return this.environment.toLowerCase() === "development";
  }
  get strict(): boolean {
    return ["production", "staging"].includes(this.environment.toLowerCase());
  }
  get production(): boolean {
    return this.environment.toLowerCase() === "production";
  }
}

type Problem = { setting: string; reason: string; fix: string; fileSetting?: string };

const DEGENERATE_KEY: Problem = {
  setting: "DM_MASTER_KEY",
  reason: "is a degenerate key (fewer than 8 different byte values, such as all zeros), so it protects nothing.",
  fix: `Generate one: ${GENERATE_KEY}`,
};

// --- round 1: loading the settings (Settings() in app/config.py) ---------------------------------

function exactOrigin(value: string): boolean {
  const p = urlsplit(value);
  if (!p) return false;
  const port = urlPort(p);
  return (
    (p.scheme === "http" || p.scheme === "https") &&
    !!p.hostname &&
    !!p.netloc &&
    port !== 0 &&
    port !== "error" &&
    !p.username &&
    !p.password &&
    !p.path &&
    !p.query &&
    !p.fragment &&
    !/[?#*\s]/.test(value) &&
    value === `${p.scheme}://${p.netloc}`
  );
}

const SERVICE_LABEL = "[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?";
const SERVICE_NAME = new RegExp(`^(?:${SERVICE_LABEL}|(?:${SERVICE_LABEL}\\.)+internal)$`, "i");

function typeProblem(key: string, field: Field, raw: string): Problem | null {
  if (raw === "" && field.emptyOk) return null;
  const say = (reason: string, fix: string): Problem => ({ setting: key, reason, fix });
  switch (field.type) {
    case "bool":
      return parseBool(raw) === undefined
        ? say("is not a yes/no value the server can read.", "Use true or false, with no spaces around it.")
        : null;
    case "int":
      return parseInt10(raw) === undefined ? say("is not a whole number.", "Use digits only, such as 30.") : null;
    case "float":
      return isFloat(raw) ? null : say("is not a number.", "Use a number such as 30 or 2.5.");
    case "uuid":
      return parseUuid(raw) ? null : say("is not a UUID.", `Generate one with ${GENERATE_UUID}`);
    case "literal":
      // Settings strips and lower-cases DM_ENVIRONMENT before checking it.
      if (field.options.includes(key === "DM_ENVIRONMENT" ? raw.trim().toLowerCase() : raw)) return null;
      if (key === "DM_CLIENT_IP_MODE") {
        return say("is not a mode the server knows.", "On a self-hosted installation use direct, caddy or unverified_proxy, in lower case.");
      }
      return say(`must be one of: ${field.options.join(", ")}.`, "Use one of those words exactly, with no spaces around it.");
    case "str": {
      const n = [...raw].length;
      return (field.min !== undefined && n < field.min) || (field.max !== undefined && n > field.max)
        ? say(`must be ${field.min ?? 0} to ${field.max} characters long.`, "Shorten it, or set a value if it is empty.")
        : null;
    }
    case "json_list": {
      let parsed: unknown;
      try {
        parsed = JSON.parse(raw);
      } catch {
        return null; // round 0 reports it
      }
      return Array.isArray(parsed) && parsed.every((x) => typeof x === "string")
        ? null
        : say("must be a JSON list of text values.", 'Write it like ["https://app.example.com"].');
    }
  }
}

function loadRound(v: View): Problem[] | null {
  // Round 0: a JSON list that is not JSON stops loading at the first such setting.
  for (const [key, field] of Object.entries(FIELD_TABLE)) {
    if (field.type !== "json_list" || !v.has(key)) continue;
    try {
      JSON.parse(v.env[key]);
    } catch {
      return [
        {
          setting: key,
          reason: "is not valid JSON, so the server cannot read the list.",
          fix: 'Write it as a JSON list with double quotes, like ["https://app.example.com"].',
        },
      ];
    }
  }
  // Round 1: every field's type and field rule, all reported together.
  const problems: Problem[] = [];
  for (const [key, field] of Object.entries(FIELD_TABLE)) {
    if (!v.has(key)) continue;
    const p = typeProblem(key, field, v.env[key]);
    if (p) problems.push(p);
  }
  for (const key of ["DM_BROWSER_USER_ORIGINS", "DM_BROWSER_ADMIN_ORIGINS"]) {
    if (!v.has(key) || problems.some((p) => p.setting === key)) continue;
    if (!v.list(key).every(exactOrigin)) {
      problems.push({
        setting: key,
        reason: "holds an entry that is not an exact origin.",
        fix: "Each entry is scheme://host or scheme://host:port, with no path, no trailing slash and no wildcard.",
      });
    }
  }
  const after = "DM_MEASUREMENT_COMPACT_AFTER_DAYS";
  if (v.has(after) && !problems.some((p) => p.setting === after) && v.int(after) < 7) {
    problems.push({ setting: after, reason: "is below 7 days, which would break reminder tracking.", fix: "Use 7 or more. The default is 30." });
  }
  const peers = "DM_TRUSTED_PROXY_PEERS";
  if (v.has(peers) && v.env[peers].trim()) {
    const specs = v.env[peers].split(",").map((s) => s.trim());
    const bad = specs.some((spec) =>
      spec.startsWith("service:") ? spec.length - 8 > 253 || !SERVICE_NAME.test(spec.slice(8)) : !spec || /[%*,[\]]/.test(spec),
    );
    if (bad) {
      problems.push({
        setting: peers,
        reason: "holds an entry that is not a Compose service name, an IP address or a range.",
        fix: "Behind the bundled proxy, use service:edge. Separate several entries with commas.",
      });
    }
  }
  if (problems.length) return problems;

  // Rounds 2 to 5: Settings' model rules, which stop at the first that fails.
  const user = v.list("DM_BROWSER_USER_ORIGINS");
  const admin = v.list("DM_BROWSER_ADMIN_ORIGINS");
  if (user.some((o) => admin.includes(o))) {
    return [
      {
        setting: "DM_BROWSER_ADMIN_ORIGINS",
        reason: "shares an origin with DM_BROWSER_USER_ORIGINS. The web app and the operator console must use different addresses.",
        fix: "Give the operator console its own address, such as https://admin.example.com.",
      },
    ];
  }
  const loopback = (o: string) => {
    const host = urlsplit(o)?.hostname ?? "";
    return host === "localhost" || /^127\.\d{1,3}\.\d{1,3}\.\d{1,3}$/.test(host) || host === "::1";
  };
  if (v.str("DM_BROWSER_COOKIE_MODE") === "loopback" && (!v.development || ![...user, ...admin].every(loopback))) {
    return [
      {
        setting: "DM_BROWSER_COOKIE_MODE",
        reason: "is loopback, which only works in development with localhost addresses.",
        fix: "Set DM_BROWSER_COOKIE_MODE=secure for an installation served over HTTPS.",
      },
    ];
  }
  if (v.str("DM_LEGACY_REFRESH_UNTIL") && !v.str("DM_LEGACY_ISSUANCE_CUTOFF")) {
    return [
      {
        setting: "DM_LEGACY_REFRESH_UNTIL",
        reason: "is set without DM_LEGACY_ISSUANCE_CUTOFF.",
        fix: "Leave both empty on a new installation.",
      },
    ];
  }
  const mode = v.opt("DM_CLIENT_IP_MODE");
  const peerList = v.str(peers).trim() ? v.str(peers).split(",") : [];
  if (mode === "tailnet") {
    return [{ setting: "DM_CLIENT_IP_MODE", reason: "names a mode the server does not support yet.", fix: "Use direct, caddy or unverified_proxy." }];
  }
  if ((mode === "caddy" || mode === "app_platform") && !peerList.length) {
    return [
      {
        setting: "DM_TRUSTED_PROXY_PEERS",
        reason: `is empty, but DM_CLIENT_IP_MODE=${mode} needs to know which proxy to trust.`,
        fix: "Behind the bundled proxy, set DM_TRUSTED_PROXY_PEERS=service:edge.",
      },
    ];
  }
  if (mode !== "caddy" && mode !== "app_platform" && peerList.length) {
    return [
      {
        setting: "DM_TRUSTED_PROXY_PEERS",
        reason: "is set, but DM_CLIENT_IP_MODE is not caddy, so nothing would read it.",
        fix: "Set DM_CLIENT_IP_MODE=caddy, or empty DM_TRUSTED_PROXY_PEERS.",
      },
    ];
  }
  return null;
}

// --- round 2: validate_for_production --------------------------------------------------------------

function exactIssuer(value: string): boolean {
  const p = urlsplit(value);
  if (!p) return false;
  const port = urlPort(p);
  return (
    p.scheme === "https" &&
    !!p.hostname &&
    port !== "error" &&
    port !== 0 &&
    p.username === null &&
    p.password === null &&
    !p.query &&
    !p.fragment &&
    !/[?#*\s]/.test(value)
  );
}

function validWebauthnOrigin(origin: string): boolean {
  const prefix = "android:apk-key-hash:";
  if (origin.startsWith(prefix)) {
    const digest = origin.slice(prefix.length);
    return /^[A-Za-z0-9_-]{43}$/.test(digest) && /[AEIMQUYcgkosw048]$/.test(digest);
  }
  const m = /^https:\/\/([^:/?#]+)(?::([0-9]+))?$/.exec(origin);
  if (!m) return false;
  const [, host, port] = m;
  if (port !== undefined && (Number(port) > 65535 || String(Number(port)) !== port)) return false;
  if (host !== host.toLowerCase() || ["localhost", "127.0.0.1", "::1"].includes(host) || host.endsWith(".localhost")) return false;
  return host.split(".").every((label) => /^[a-z0-9-]+$/.test(label) && !label.startsWith("-") && !label.endsWith("-"));
}

const DEV_AUDIENCES = ["dossiermd:development:user", "dossiermd:development:admin"];

function productionRound(v: View, file: Env, component: Component): Problem[] {
  const out: Problem[] = [];
  const add = (setting: string, reason: string, fix: string, fileSetting?: string) => out.push({ setting, reason, fix, fileSetting });
  if (!v.str("DM_REDIS_URL").trim()) add("DM_REDIS_URL", "is empty. In production the API needs Redis to admit sign-ins.", "Set your Redis address. Under Compose it is set for you.");
  if (v.list("DM_CORS_ORIGINS").includes("*")) add("DM_CORS_ORIGINS", "allows every site. The API sends sign-in cookies cross-origin, so any page could act as the signed-in person.", "List the exact origins, for example [\"https://app.example.com\"].");
  else if (v.list("DM_CORS_ORIGINS").some((o) => !o.toLowerCase().startsWith("https://"))) add("DM_CORS_ORIGINS", "lists a plain http:// origin, such as the localhost development defaults. Any page served there could act as the signed-in person.", "List only your https:// origins, for example [\"https://app.example.com\",\"https://admin.example.com\"].");
  const mode = v.opt("DM_CLIENT_IP_MODE");
  const trust = v.bool("DM_TRUST_PROXY_HEADERS");
  const profiles = "Behind the proxy from the install guide, set DM_CLIENT_IP_MODE=caddy and DM_TRUSTED_PROXY_PEERS=service:edge. With nothing in front of the API, set DM_CLIENT_IP_MODE=direct.";
  if (mode === null) {
    if (trust) add("DM_TRUST_PROXY_HEADERS", "is an old setting that now needs DM_CLIENT_IP_MODE beside it.", `Remove DM_TRUST_PROXY_HEADERS. ${profiles}`);
    else add("DM_CLIENT_IP_MODE", "is not set. Production needs you to say where client addresses come from.", profiles);
  } else if (trust && mode === "direct") {
    add("DM_TRUST_PROXY_HEADERS", "contradicts DM_CLIENT_IP_MODE=direct.", "Remove DM_TRUST_PROXY_HEADERS.");
  }
  for (const [key, what] of [
    ["DM_BROWSER_USER_ORIGINS", "the web app"],
    ["DM_BROWSER_ADMIN_ORIGINS", "the operator console"],
  ]) {
    const list = v.list(key);
    if (!v.has(key) || !list.length || list.some((o) => urlsplit(o)?.scheme !== "https")) {
      add(key, `must be set in the file, not empty, and every origin must start with https://.`, `Set it to the address of ${what}, like ["https://app.example.com"].`);
    }
  }
  for (const key of [
    "DM_AUTH_DEPLOYMENT_EPOCH",
    "DM_AUTH_REGION",
    "DM_AUTH_USER_ISSUER",
    "DM_AUTH_ADMIN_ISSUER",
    "DM_AUTH_USER_AUDIENCE",
    "DM_AUTH_ADMIN_AUDIENCE",
  ]) {
    if (!v.has(key)) add(key, "is not set. Production needs every DM_AUTH_ setting written in the file.", "Add it with the value the install guide gives.");
  }
  const epoch = parseUuid(v.str("DM_AUTH_DEPLOYMENT_EPOCH")) ?? "";
  if (/^0{31}[01]$/.test(epoch)) add("DM_AUTH_DEPLOYMENT_EPOCH", "is the development value.", `Generate a random UUID once and never change it: ${GENERATE_UUID}`);
  const region = v.str("DM_AUTH_REGION");
  if (region === "development" || !/^[a-z0-9][a-z0-9-]{0,31}$/.test(region)) {
    add("DM_AUTH_REGION", "must be a short name for this installation: lowercase letters, digits and hyphens, up to 32 characters, and not development.", "Use a name such as home.");
  }
  for (const realm of ["USER", "ADMIN"]) {
    if (!exactIssuer(v.str(`DM_AUTH_${realm}_ISSUER`))) {
      add(`DM_AUTH_${realm}_ISSUER`, "must be an https:// address with no user name, password, query, fragment or wildcard.", `Use the ${realm === "USER" ? "web app" : "operator console"}'s address, such as https://${realm === "USER" ? "app" : "admin"}.example.com.`);
    }
    const aud = v.str(`DM_AUTH_${realm}_AUDIENCE`);
    if (!aud.trim() || DEV_AUDIENCES.includes(aud) || aud.includes("*") || /\s/.test(aud)) {
      add(`DM_AUTH_${realm}_AUDIENCE`, "must be set, must not be the development value, and must have no spaces or wildcards.", `Use dossiermd:<installation name>:${realm.toLowerCase()}, such as dossiermd:home:${realm.toLowerCase()}.`);
    }
  }
  if (v.str("DM_AUTH_USER_AUDIENCE") === v.str("DM_AUTH_ADMIN_AUDIENCE")) {
    add("DM_AUTH_USER_AUDIENCE", "is the same as DM_AUTH_ADMIN_AUDIENCE. The two sign-in realms need different names.", "End one in :user and the other in :admin.");
  }
  if (v.str("DM_AUTH_USER_ISSUER") === v.str("DM_AUTH_ADMIN_ISSUER")) {
    add("DM_AUTH_USER_ISSUER", "is the same as DM_AUTH_ADMIN_ISSUER. Patient and operator tokens need different issuers.", "Use the web app's address for one and the operator console's for the other, such as https://app.example.com and https://admin.example.com.");
  }
  const ttl = (key: string) => v.int(key);
  for (const key of [
    "DM_ACCESS_TOKEN_TTL_SECONDS",
    "DM_REFRESH_TOKEN_TTL_SECONDS",
    "DM_SESSION_IDLE_TTL_SECONDS",
    "DM_SESSION_ABSOLUTE_TTL_SECONDS",
    "DM_ADMIN_ACCESS_TOKEN_TTL_SECONDS",
    "DM_ADMIN_SESSION_IDLE_TTL_SECONDS",
    "DM_ADMIN_SESSION_ABSOLUTE_TTL_SECONDS",
  ]) {
    if (ttl(key) <= 0) add(key, "must be more than 0 seconds.", "Remove the line to use the default.");
  }
  if (ttl("DM_ACCESS_TOKEN_TTL_SECONDS") > 900) add("DM_ACCESS_TOKEN_TTL_SECONDS", "is over 900 seconds (15 minutes).", "Use 900 or less, or remove the line.");
  if (ttl("DM_SESSION_IDLE_TTL_SECONDS") > ttl("DM_SESSION_ABSOLUTE_TTL_SECONDS")) {
    add("DM_SESSION_IDLE_TTL_SECONDS", "is longer than DM_SESSION_ABSOLUTE_TTL_SECONDS.", "Make the idle time the shorter of the two.");
  }
  for (const [key, ceiling, words] of [
    ["DM_ADMIN_ACCESS_TOKEN_TTL_SECONDS", 300, "5 minutes"],
    ["DM_ADMIN_SESSION_IDLE_TTL_SECONDS", 1800, "30 minutes"],
    ["DM_ADMIN_SESSION_ABSOLUTE_TTL_SECONDS", 28800, "8 hours"],
  ] as const) {
    if (ttl(key) > ceiling) add(key, `is over ${ceiling} seconds (${words}), the most an operator session may last.`, `Use ${ceiling} or less, or remove the line.`);
  }
  if (ttl("DM_ADMIN_SESSION_IDLE_TTL_SECONDS") > ttl("DM_ADMIN_SESSION_ABSOLUTE_TTL_SECONDS")) {
    add("DM_ADMIN_SESSION_IDLE_TTL_SECONDS", "is longer than DM_ADMIN_SESSION_ABSOLUTE_TTL_SECONDS.", "Make the idle time the shorter of the two.");
  }
  const selfHosted = v.str("DM_DEPLOYMENT_KIND") === "self_hosted";
  if (v.production && selfHosted && !v.has("DM_EMAIL_BACKEND")) {
    add("DM_EMAIL_BACKEND", "is not set. Production needs you to choose how email is sent.", "Set smtp to send mail, or console to print it to the API log.");
  }
  if (v.bool("DM_DEVELOPMENT_DOCS")) add("DM_DEVELOPMENT_DOCS", "is on. It is for development only.", "Set DM_DEVELOPMENT_DOCS=false.");
  const jwt = v.str("DM_JWT_SECRET");
  if (jwt.trim() === "" || jwt.trim() === PUBLISHED_JWT_SECRET) {
    add("DM_JWT_SECRET", "is empty or still the example value. It signs every sign-in token.", `Generate one: ${GENERATE_TOKEN}`);
  } else if (jwtSecretEntropyBytes(jwt) < 32) {
    add("DM_JWT_SECRET", "carries less than 32 bytes of randomness, so it is too weak to sign sign-in tokens.", `Generate one: ${GENERATE_TOKEN}`);
  }
  if (databasePassword(v.str("DM_DATABASE_URL")) === "dossiermd") {
    add("DM_DATABASE_URL", "uses the published development database password.", `Set DM_POSTGRES_PASSWORD in .env; Compose builds the address from it. Generate one: ${GENERATE_TOKEN}`);
  }
  if (v.str("DM_SESSION_MODE") !== "enforce") {
    add("DM_SESSION_MODE", "is not enforce. Production and staging need server-side sessions.", "Set DM_SESSION_MODE=enforce.");
  }
  if (v.str("DM_TNO_MODE") !== "enforce") {
    add("DM_TNO_MODE", "is not enforce. Production and staging keep no standing family key on the server.", "Set DM_TNO_MODE=enforce, or remove the line under Compose, which uses enforce.");
  }
  const recoveryToken = v.str("DM_RECOVERY_HSM_TOKEN").trim();
  if (recoveryToken && ([...recoveryToken].length < 32 || recoveryToken.startsWith("dev-only"))) {
    add("DM_RECOVERY_HSM_TOKEN", "is shorter than 32 characters or the published development value.", `Generate one: ${GENERATE_TOKEN}. Leave it empty to keep 72-hour recovery off.`);
  }
  if (v.str("DM_AI_SERVICE_URL") && [...v.str("DM_AI_SERVICE_TOKEN")].length < 32) {
    add("DM_AI_SERVICE_TOKEN", "is shorter than 32 characters. The AI service refuses every call without it.", `Generate one: ${GENERATE_TOKEN}`);
  }
  const backend = v.str("DM_KMS_BACKEND").trim().toLowerCase();
  const workerToken = component === "worker" && "DM_KMS_WORKER_TOKEN";
  if (!["local", "service", "vault"].includes(backend)) {
    add("DM_KMS_BACKEND", "is not one of local, service or vault.", "Under Compose, leave it as it is: Compose uses service.");
  } else if (backend === "service") {
    if (!v.str("DM_KMS_SERVICE_URL")) add("DM_KMS_SERVICE_URL", "is empty.", "Use http://kms:8002, the key service container.");
    const token = v.str("DM_KMS_SERVICE_TOKEN");
    const fileName = workerToken || "DM_KMS_SERVICE_TOKEN";
    if ([...token].length < 32) {
      add("DM_KMS_SERVICE_TOKEN", "is shorter than 32 characters. It is the API's credential for the key service.", `Generate one for ${fileName}: ${GENERATE_TOKEN}`, workerToken || undefined);
    } else if (token.startsWith("dev-only")) {
      add("DM_KMS_SERVICE_TOKEN", "is the published development value.", `Generate one for ${fileName}: ${GENERATE_TOKEN}`, workerToken || undefined);
    }
    const host = v.str("DM_KMS_SERVICE_URL").split("://").pop()!.split("/")[0].split(":")[0].toLowerCase();
    if (host.includes(".") && !host.endsWith(".internal")) {
      add("DM_KMS_SERVICE_URL", "points at an address that looks public. Data keys travel over this connection.", "Use http://kms:8002, on the private Compose network.");
    }
    if (v.str("DM_MASTER_KEY").trim()) {
      add("DM_MASTER_KEY", "is visible to the API although the key service holds the key.", "Under Compose this cannot happen: Compose blanks it. Without Compose, remove it from the API's environment.");
    }
  } else if (backend === "vault") {
    if (!v.str("DM_VAULT_ADDR")) add("DM_VAULT_ADDR", "is empty, but DM_KMS_BACKEND=vault needs it.", "Set your Vault address, starting with https://.");
    if (!v.str("DM_VAULT_TOKEN") && !(v.str("DM_VAULT_ROLE_ID") && v.str("DM_VAULT_SECRET_ID"))) {
      add("DM_KMS_BACKEND", "is vault, but no Vault credential is set.", "Set DM_VAULT_ROLE_ID and DM_VAULT_SECRET_ID (preferred), or DM_VAULT_TOKEN.");
    }
    if (v.str("DM_VAULT_ADDR") && !v.str("DM_VAULT_ADDR").toLowerCase().startsWith("https://")) {
      add("DM_VAULT_ADDR", "does not start with https://. Data keys come back over this connection.", "Use the https:// address of your Vault.");
    }
  } else if (!v.bool("DM_ALLOW_LOCAL_KMS_IN_PROD")) {
    add(
      "DM_KMS_BACKEND",
      "is local, so the master key would sit in the same process that reads uploaded files. Production refuses that unless you accept it.",
      "Use the key service (the Compose default), or set DM_ALLOW_LOCAL_KMS_IN_PROD=true to accept the risk.",
    );
  }
  if (v.bool("DM_AUTO_CREATE_SCHEMA")) add("DM_AUTO_CREATE_SCHEMA", "is on. In production you run the database migrations yourself.", "Set DM_AUTO_CREATE_SCHEMA=false and run python -m app.cli migrate, as the install guide shows.");
  if (v.bool("DM_SQL_ECHO")) add("DM_SQL_ECHO", "is on. It writes encrypted values, password hashes and health data to the log.", "Set DM_SQL_ECHO=false.");
  if (!v.str("DM_WEB_BASE_URL").trim() && !v.str("DM_PUBLIC_BASE_URL").trim()) {
    add("DM_WEB_BASE_URL", "is empty. Invitation, share and password-reset links are built from it.", "Set it to the web app's address, such as https://app.example.com.");
  }
  for (const key of ["DM_WEB_BASE_URL", "DM_PUBLIC_BASE_URL"]) {
    const value = v.str(key).trim();
    if (value && !value.toLowerCase().startsWith("https://")) add(key, "is not an https:// address. Links in email carry tokens, so they never go over plain HTTP.", "Use the https:// address people open, such as https://app.example.com.");
  }
  // Empty means no console: operator sign-in refuses, and the start-up allows it (app/config.py).
  if (v.str("DM_ADMIN_CONSOLE_ORIGIN") && !consoleVerdict(v).ok) add("DM_ADMIN_CONSOLE_ORIGIN", "is not a usable operator console origin, so operator sign-in could never work.", "Use the console's own https:// address with a host name and no path, such as https://admin.example.com, and see the operator sign-in check below.");
  if (!v.bool("DM_EMAIL_VERIFICATION") && v.str("DM_SIGNUP_MODE") !== "invite") {
    add("DM_EMAIL_VERIFICATION", "is off while sign-up is open, so anyone on the network could sign up with any address, including yours, without proving it.", "Set up SMTP and keep verification on, or set DM_SIGNUP_MODE=invite.");
  }
  if (v.bool("DM_EMAIL_VERIFICATION") && !(v.str("DM_EMAIL_BACKEND") === "smtp" && v.str("DM_SMTP_HOST").trim())) {
    add("DM_EMAIL_VERIFICATION", "is on, but no SMTP server is set, so nobody could receive their sign-up code.", "Set DM_EMAIL_BACKEND=smtp and DM_SMTP_HOST, or set DM_EMAIL_VERIFICATION=false with DM_SIGNUP_MODE=invite.");
  }
  const blob = v.str("DM_BLOB_BACKEND").toLowerCase();
  if (blob === "s3" && !v.opt("DM_BLOB_S3_BUCKET")) add("DM_BLOB_BACKEND", "is s3, but DM_BLOB_S3_BUCKET is empty.", "Set the bucket and its endpoint, region and keys, or use db.");
  else if (blob === "fs" && !v.opt("DM_BLOB_FS_ROOT")) add("DM_BLOB_BACKEND", "is fs, but DM_BLOB_FS_ROOT is empty.", "Set DM_BLOB_FS_ROOT to a mounted directory, or use db.");
  if (backend === "local") {
    const p = masterKeyProblem(v.str("DM_MASTER_KEY"));
    if (p) out.push(p);
  } else if (degenerateKey(v.str("DM_MASTER_KEY"))) {
    out.push(DEGENERATE_KEY);
  }
  const after = v.str("DM_INBOUND_IMAP_AFTER").trim();
  if (after !== "delete" && !(after.startsWith("move:") && after.slice(5).trim())) {
    add("DM_INBOUND_IMAP_AFTER", "must be delete or move:<folder>.", "Use delete, or move: followed by a folder name.");
  }
  if (v.production) {
    const rp = v.str("DM_WEBAUTHN_RP_ID").trim().toLowerCase().replace(/\.+$/, "");
    if (["localhost", "127.0.0.1", "::1"].includes(rp) || rp.endsWith(".localhost")) {
      add("DM_WEBAUTHN_RP_ID", "is localhost. Passkeys are bound to this name.", "Set it to the web app's host, such as app.example.com.");
    }
    const origins = v.str("DM_WEBAUTHN_ORIGINS").split(",").map((o) => o.trim()).filter(Boolean);
    if (!origins.length || !origins.every(validWebauthnOrigin)) {
      add("DM_WEBAUTHN_ORIGINS", "must list only your public https:// addresses, not localhost.", "Set it to the web app's address, such as https://app.example.com.");
    }
  }
  return out;
}

function masterKeyProblem(raw: string): Problem | null {
  const key = raw.trim();
  if (!key) return { setting: "DM_MASTER_KEY", reason: "is empty.", fix: `Generate one: ${GENERATE_KEY}` };
  if (decodedKeyLength(key) !== 32) {
    return { setting: "DM_MASTER_KEY", reason: "does not decode to exactly 32 bytes (base64 or hex).", fix: `Generate one: ${GENERATE_KEY}` };
  }
  return degenerateKey(key) ? DEGENERATE_KEY : null;
}

// --- every environment (Settings.validate_startup_secrets), development included ------------------

function secretsRound(v: View): Problem[] {
  const out: Problem[] = [];
  const jwt = v.str("DM_JWT_SECRET").trim();
  if (jwt === "" || jwt === PUBLISHED_JWT_SECRET) {
    out.push({ setting: "DM_JWT_SECRET", reason: "is empty or the published example value, so anyone could sign in as any user or operator.", fix: `Generate one: ${GENERATE_TOKEN}` });
  } else if (jwtSecretEntropyBytes(jwt) < 32) {
    out.push({ setting: "DM_JWT_SECRET", reason: "carries less than 32 bytes of randomness, so it is too weak to sign sign-in tokens.", fix: `Generate one: ${GENERATE_TOKEN}` });
  }
  if (degenerateKey(v.str("DM_MASTER_KEY"))) out.push(DEGENERATE_KEY);
  return out;
}

// --- the API's later rounds (app/main.py lifespan) -----------------------------------------------

function probeRound(v: View): Problem[] | null {
  if (v.str("DM_KMS_BACKEND").trim().toLowerCase() !== "service") return null;
  const probe = v.str("DM_KMS_PROBE_TOKEN");
  // eslint-disable-next-line no-control-regex
  if ([...probe].length < 32 || !/^[\x00-\x7f]*$/.test(probe)) {
    return [{ setting: "DM_KMS_PROBE_TOKEN", reason: "is shorter than 32 characters or not plain ASCII. It is the readiness check's own credential.", fix: `Generate one: ${GENERATE_TOKEN}` }];
  }
  if (probe === v.str("DM_KMS_SERVICE_TOKEN")) {
    return [{ setting: "DM_KMS_PROBE_TOKEN", reason: "is the same as DM_KMS_SERVICE_TOKEN.", fix: "Generate a separate value. Never derive one token from another." }];
  }
  if (v.strict && probe.startsWith("dev-only")) {
    return [{ setting: "DM_KMS_PROBE_TOKEN", reason: "is the published development value.", fix: `Generate one: ${GENERATE_TOKEN}` }];
  }
  return null;
}

// --- the key service (kms/main.py), which stops at its first problem ------------------------------

function kmsRound(env: Env): Problem | null {
  const get = (k: string) => (env[k] ?? "").trim();
  const master = masterKeyProblem(env.DM_MASTER_KEY ?? "");
  if (master) return master;
  const service = get("DM_KMS_SERVICE_TOKEN");
  const worker = get("DM_KMS_WORKER_TOKEN");
  const probe = get("DM_KMS_PROBE_TOKEN");
  const tokenFix = `Generate one: ${GENERATE_TOKEN}`;
  if (!service) return { setting: "DM_KMS_SERVICE_TOKEN", reason: "is empty.", fix: tokenFix };
  if ([...service].length < 32) return { setting: "DM_KMS_SERVICE_TOKEN", reason: "is shorter than 32 characters.", fix: tokenFix };
  if (worker && [...worker].length < 32) return { setting: "DM_KMS_WORKER_TOKEN", reason: "is shorter than 32 characters.", fix: tokenFix };
  if (worker && worker === service) return { setting: "DM_KMS_WORKER_TOKEN", reason: "is the same as DM_KMS_SERVICE_TOKEN.", fix: "Generate a separate value for each token." };
  // eslint-disable-next-line no-control-regex
  if ([...probe].length < 32 || !/^[\x00-\x7f]*$/.test(probe)) return { setting: "DM_KMS_PROBE_TOKEN", reason: "is shorter than 32 characters or not plain ASCII.", fix: tokenFix };
  if (probe === service || (worker && probe === worker)) return { setting: "DM_KMS_PROBE_TOKEN", reason: "is the same as another key-service token.", fix: "Generate a separate value for each token." };
  if (["production", "staging"].includes(get("DM_ENVIRONMENT").toLowerCase())) {
    const dev = ["DM_KMS_SERVICE_TOKEN", "DM_KMS_WORKER_TOKEN", "DM_KMS_PROBE_TOKEN"].find((k) => get(k).startsWith("dev-only"));
    if (dev) return { setting: dev, reason: "is a published development value, which staging and production refuse.", fix: tokenFix };
  }
  const spread: Record<string, number> = {};
  for (const key of ["DM_KMS_SPREAD_WINDOW_SECONDS", "DM_KMS_API_SPREAD_ALERT", "DM_KMS_API_SPREAD_LIMIT"]) {
    const n = env[key] ? pyInt(env[key]) : 0;
    if (n === undefined) return { setting: key, reason: "is not a whole number.", fix: "Use digits only, or remove the line to use the default." };
    if (n < 0) return { setting: key, reason: "is negative.", fix: "Use 0 or more." };
    spread[key] = n;
  }
  if (spread.DM_KMS_API_SPREAD_LIMIT && !worker) {
    return { setting: "DM_KMS_API_SPREAD_LIMIT", reason: "is on, but DM_KMS_WORKER_TOKEN is empty, so the worker's nightly jobs would be capped too.", fix: "Set DM_KMS_WORKER_TOKEN, or set the limit to 0." };
  }
  const canaries = (env.DM_KMS_CANARY_FAMILIES ?? "").split(",").map((s) => s.trim()).filter(Boolean);
  if (!canaries.every(isPythonUuid)) return { setting: "DM_KMS_CANARY_FAMILIES", reason: "holds an entry that is not a family id.", fix: "List family ids (UUIDs), separated by commas." };
  const rate = get("DM_KMS_RATE_LIMIT_PER_MIN") || "6000";
  if (!/^[0-9]+$/.test(rate) || Number(rate) < 601 || Number(rate) > 6000) {
    return { setting: "DM_KMS_RATE_LIMIT_PER_MIN", reason: "must be a whole number from 601 to 6000.", fix: "Remove the line to use 6000." };
  }
  return null;
}

// --- operator sign-in (Settings.operator_console) -----------------------------------------------

const DNS_NAME = /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*$/;

function consoleVerdict(v: View): ConsoleVerdict {
  const problems: { setting: string; reason: string }[] = [];
  const origin = v.str("DM_ADMIN_CONSOLE_ORIGIN");
  const parts = urlsplit(origin);
  const port = parts ? urlPort(parts) : "error";
  if (!parts || port === "error") {
    return { ok: false, problems: [{ setting: "DM_ADMIN_CONSOLE_ORIGIN", reason: "is not an address the server can read." }] };
  }
  const host = parts.hostname ?? "";
  const canonical = `${parts.scheme}://${host}${port === null ? "" : `:${port}`}`;
  const plainHttp = parts.scheme === "http" && host === "localhost";
  const dev = v.development;
  if (origin !== canonical) problems.push({ setting: "DM_ADMIN_CONSOLE_ORIGIN", reason: "must be exactly scheme://host or scheme://host:port, in lower case, with no path or trailing slash." });
  if (port === 0 || port === ({ https: 443, http: 80 } as Record<string, number>)[parts.scheme]) problems.push({ setting: "DM_ADMIN_CONSOLE_ORIGIN", reason: "names the default port. Leave the port out." });
  if (!DNS_NAME.test(host) || /^[0-9.]+$/.test(host)) problems.push({ setting: "DM_ADMIN_CONSOLE_ORIGIN", reason: "must use a host name, not an IP address." });
  if (!(parts.scheme === "https" || (plainHttp && dev))) problems.push({ setting: "DM_ADMIN_CONSOLE_ORIGIN", reason: "must start with https:// (plain http works only for localhost in development)." });
  if (v.bool("DM_ADMIN_PRIVATE") && (port !== null || parts.scheme !== "https")) problems.push({ setting: "DM_ADMIN_PRIVATE", reason: "is true, so the console address must be https:// on the default port. Leave it false unless the console is on a private network." });
  if (v.bool("DM_ADMIN_PRIVATE") === false && v.str("DM_DEPLOYMENT_KIND") === "hosted" && v.production) problems.push({ setting: "DM_DEPLOYMENT_KIND", reason: "is hosted. Leave it unset on a self-hosted installation." });
  const rp = v.str("DM_ADMIN_WEBAUTHN_RP_ID");
  if (rp && rp !== host) problems.push({ setting: "DM_ADMIN_WEBAUTHN_RP_ID", reason: "differs from the console's host. Leave it empty." });
  const adminWebauthn = v.list("DM_ADMIN_WEBAUTHN_ORIGINS");
  if (adminWebauthn.length && !(adminWebauthn.length === 1 && adminWebauthn[0] === origin)) problems.push({ setting: "DM_ADMIN_WEBAUTHN_ORIGINS", reason: "differs from the console's origin. Leave it empty." });
  const admin = v.list("DM_BROWSER_ADMIN_ORIGINS");
  if (!(admin.length === 1 && admin[0] === origin)) problems.push({ setting: "DM_BROWSER_ADMIN_ORIGINS", reason: "must hold exactly one entry, equal to DM_ADMIN_CONSOLE_ORIGIN." });
  if (v.list("DM_BROWSER_USER_ORIGINS").includes(origin)) problems.push({ setting: "DM_BROWSER_USER_ORIGINS", reason: "includes the console's origin. The web app and the console need different addresses." });
  const webauthn = v.str("DM_WEBAUTHN_ORIGINS").split(",").map((o) => o.trim()).filter(Boolean);
  if (webauthn.includes(origin)) problems.push({ setting: "DM_WEBAUTHN_ORIGINS", reason: "includes the console's origin. List only the web app there." });
  if (host === v.str("DM_WEBAUTHN_RP_ID") && !(plainHttp && dev)) problems.push({ setting: "DM_WEBAUTHN_RP_ID", reason: "is the console's host. Patient passkeys and operator passkeys need different hosts." });
  return { ok: problems.length === 0, problems };
}

// --- notes: things worth knowing that do not stop the start-up ------------------------------------

function notesFor(file: Env, api: View, run: Run, template: Env | undefined): Note[] {
  const notes: Note[] = [];
  const env = api.environment.toLowerCase();
  if (!["development", "staging", "production"].includes(env)) {
    notes.push({ tone: "warn", setting: "DM_ENVIRONMENT", text: "is not development, staging or production, so none of the production checks run. Use production for an installation that holds real data." });
  }
  if (!api.strict && api.str("DM_SESSION_MODE") !== "enforce") {
    notes.push({ tone: "warn", setting: "DM_SESSION_MODE", text: "is prepare, so the web app and the operator console cannot sign anyone in. Set it to enforce. Once anyone has signed in, the API refuses to start with prepare again." });
  }
  if (api.production && api.str("DM_EMAIL_BACKEND") === "console") {
    notes.push({ tone: "info", setting: "DM_EMAIL_BACKEND", text: "is console: invitation and password-reset links appear only in the API log." });
  }
  if (api.strict) {
    if (!file.DM_ACCOUNT_POLICY_CONTROLLER) notes.push({ tone: "warn", setting: "DM_ACCOUNT_POLICY_CONTROLLER", text: "still has its default, DossierMD. As the data controller of your own installation, name yourself." });
    for (const key of ["DM_ACCOUNT_TERMS_URL", "DM_ACCOUNT_PRIVACY_URL"]) {
      if (!file[key]) notes.push({ tone: "warn", setting: key, text: "is empty, so the sign-up form links to no document. As the data controller of your own installation, link your own." });
    }
  }
  if (api.str("DM_DEPLOYMENT_KIND") === "hosted") {
    notes.push({ tone: "warn", setting: "DM_DEPLOYMENT_KIND", text: "is hosted. That turns on checks for the project's hosted service, which this lab does not model. Leave it unset when you run DossierMD yourself." });
  }
  const edge = file.DM_EDGE_BIND ?? "";
  if (/compose\.(selfhost|quickstart)\.yml/.test(file.COMPOSE_FILE ?? "") && edge !== "127.0.0.1" && privateAddressError(edge)) {
    notes.push({ tone: "warn", setting: "DM_EDGE_BIND", text: "is not a private address, so the web app can be open to the internet. We strongly advise against that. Set it to the server's address on your home network or VPN." });
  }
  if (run !== "direct") {
    const fixed = composeFixed(run);
    for (const [key, forced] of Object.entries(fixed)) {
      const mine = file[key];
      // Compose also blanks settings that only the key service or the worker should hold;
      // those are not mistakes. Only a value the reader changed on purpose is worth a note.
      if (!forced || key === "DM_KMS_BACKEND" || mine === undefined || mine === forced) continue;
      if (template && template[key] === mine) continue;
      notes.push({ tone: "info", setting: key, text: "has no effect on the API: docker-compose.yml sets its own value there. To change it, override it in docker-compose.override.yml." });
    }
    if (run === "compose" && file.DM_KMS_BACKEND && file.DM_KMS_BACKEND !== "service" && template?.DM_KMS_BACKEND !== file.DM_KMS_BACKEND) {
      notes.push({ tone: "info", setting: "DM_KMS_BACKEND", text: "is ignored under Compose, which uses the key service. To keep the key in the API, choose the local key override above." });
    }
  }
  return notes;
}

// --- putting it together -------------------------------------------------------------------------

function tag(component: Component, problems: Problem[]): Finding[] {
  return problems.map((p) => ({ component, ...p }));
}

function apiOrWorker(env: Env, file: Env, component: "api" | "worker"): { findings: Finding[]; loaded: View | null } {
  const v = new View(env);
  const load = loadRound(v);
  if (load) return { findings: tag(component, load), loaded: null };
  if (v.strict) {
    const prod = productionRound(v, file, component);
    if (prod.length) return { findings: tag(component, prod), loaded: v };
  } else {
    const secrets = secretsRound(v);
    if (secrets.length) return { findings: tag(component, secrets), loaded: v };
  }
  if (component === "api") {
    const probe = probeRound(v);
    if (probe) return { findings: tag(component, probe), loaded: v };
    if (v.str("DM_KMS_BACKEND").trim().toLowerCase() === "local") {
      const key = masterKeyProblem(v.str("DM_MASTER_KEY"));
      if (key) return { findings: tag(component, [key]), loaded: v };
    }
  }
  return { findings: [], loaded: v };
}

export interface CheckOptions {
  run: Run;
  /** Replace DM_ENVIRONMENT before checking, to see what another environment would refuse. */
  environment?: string;
  /** The parsed .env.example, so notes can tell a changed setting from the example's own. */
  template?: Env;
}

/**
 * Docker Compose itself refuses to start while a `${VAR:?}` in docker-compose.yml is unset or
 * empty, before any container runs: the settings it names, each with the service that needs it.
 */
export function composeRequired(file: Env, run: Run): Finding[] {
  if (run === "direct") return [];
  const findings: Finding[] = [];
  for (const component of ["api", "worker", "kms"] as const) {
    for (const value of Object.values(COMPOSE_TABLE.services[component])) {
      for (const [, name] of value.matchAll(/\$\{([A-Za-z_][A-Za-z0-9_]*):\?[^}]*\}/g)) {
        if ((file[name] ?? "").trim() || findings.some((f) => f.setting === name)) continue;
        findings.push({ component, setting: name, reason: "is not set in .env, and Docker Compose refuses to start without it.", fix: `Generate one: ${GENERATE_TOKEN}, or create .env with python3 scripts/make_env.py.` });
      }
    }
  }
  return findings;
}

export function checkEnv(fileIn: Env, options: CheckOptions): Report {
  const file = { ...fileIn };
  if (options.environment) file.DM_ENVIRONMENT = options.environment;
  const envs = componentEnvs(file, options.run);
  const required = composeRequired(file, options.run);
  if (required.length) {
    return {
      environment: new View(envs.api ?? file).environment,
      components: Object.keys(envs) as Component[],
      findings: required,
      refusals: [...new Set(required.map((f) => f.setting))].sort(),
      notes: [],
      console: null,
    };
  }
  const findings: Finding[] = [];
  let consoleResult: ConsoleVerdict | null = null;
  let apiView = new View(envs.api ?? file);
  for (const component of ["api", "worker"] as const) {
    const env = envs[component];
    if (!env) continue;
    const { findings: f, loaded } = apiOrWorker(env, file, component);
    findings.push(...f);
    if (component === "api" && loaded) {
      apiView = loaded;
      consoleResult = consoleVerdict(loaded);
    }
  }
  if (envs.kms) {
    const p = kmsRound(envs.kms);
    if (p) findings.push({ component: "kms", ...p });
  }
  return {
    environment: apiView.environment,
    components: Object.keys(envs) as Component[],
    findings,
    refusals: [...new Set(findings.map((f) => f.setting))].sort(),
    notes: notesFor(file, apiView, options.run, options.template),
    console: consoleResult,
  };
}

/** Only the first round, loading the settings: the settings it refuses, or [] when it loads. */
export function loadRefusals(env: Env): string[] {
  return (loadRound(new View(env)) ?? []).map((p) => p.setting);
}
